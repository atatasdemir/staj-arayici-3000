"""FastAPI application: JSON API (/api/*) + server-rendered UI (Jinja2 + HTMX).

The web server never runs Playwright or scrapers: "Scrape now" launches the
`python -m internhunt scrape` CLI as a separate subprocess (see scrape.py)
and streams progress by re-reading SQLite rows.
"""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from internhunt import fake
from internhunt.api import api_router
from internhunt.config import Config, assets_dir, load_config
from internhunt.db import (
    STATUSES,
    STATUS_LABELS,
    Database,
    parse_listing_filters,
)
from internhunt.relevance import annotate, query_listings
from internhunt.formatting import (
    days_left_label,
    days_until,
    format_date,
    format_datetime,
    format_description,
    unescape_text,
)
from internhunt.sections import CLOSING_SOON_DAYS, group_listings
from internhunt.sources import SOURCE_LABELS
from internhunt.import_url import ImportURLError, fetch_listing_from_url
from internhunt.scrape import (
    NoRunnableSources,
    ScrapeConflict,
    SpawnFailure,
    fail_stale_runs,
    start_scrape_via_subprocess,
    upsert_listing,
)
from internhunt.security import BasicAuthMiddleware, check_bind_address
from internhunt.sources import ADAPTERS


# (column, order, label): the choices of the "Sırala" dropdown. The form sends
# "column:order" as one `sort` value; separate sort/order params work too.
SORT_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("first_seen", "desc", "En son eklenen"),
    ("relevance", "desc", "En uygun"),
    ("deadline", "asc", "Son başvurusu en yakın"),
    ("posted_date", "desc", "İlan tarihi (yeniden eskiye)"),
    ("last_seen", "desc", "Son görülme"),
    ("title", "asc", "Başlık (A-Z)"),
    ("company", "asc", "Şirket (A-Z)"),
)

# Display names for the raw values stored by scrape.py.
RUN_STATUS_LABELS: dict[str, str] = {
    "running": "çalışıyor",
    "pending": "bekliyor",
    "success": "başarılı",
    "partial": "kısmen başarılı",
    "failed": "başarısız",
    "skipped": "atlandı",
}
TRIGGER_LABELS: dict[str, str] = {
    "manual": "elle",
    "startup": "açılışta otomatik",
    "scheduled": "zamanlanmış",
}


def _is_htmx(request: Request) -> bool:
    """HTMX partial requests get a fragment; normal requests get a full page."""
    return request.headers.get("hx-request", "").lower() == "true"


def _static_version(path: Path) -> str:
    """Cache-busting tag for app.css, so new markup never meets an old stylesheet."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10] if path.is_file() else "0"


def _ui_filters(params) -> dict:
    """parse_listing_filters(), plus the dropdown's combined "column:order" sort."""
    filters = parse_listing_filters(params)
    column, separator, order = filters["sort"].partition(":")
    if separator:
        filters["sort"], filters["order"] = column, order
    return filters


def _active_filters(filters: dict) -> list[str]:
    """Human-readable names of the filters narrowing the current list."""
    active = [
        f"“{filters['q']}”" if filters["q"] else "",
        SOURCE_LABELS.get(filters["source"], filters["source"]),
        filters["city"],
        STATUS_LABELS.get(filters["status"], filters["status"]) if filters["status"] else "",
        "Sadece yeni" if filters["new_only"] else "",
        "Yıldızlı" if filters["starred"] else "",
        "Alakasızlar dahil" if filters["show_irrelevant"] else "",
    ]
    return [label for label in active if label]


def _list_context(db: Database, cfg: Config, filters: dict) -> dict:
    listings, hidden = query_listings(db, cfg.relevance, filters)
    if filters["sort"] == "deadline":
        # SQLite puts missing deadlines first; a listing without one is never urgent.
        listings.sort(key=lambda listing: not listing["deadline"])
    return {
        "sections": group_listings(listings),
        "result_count": len(listings),
        "hidden_count": hidden,
        "filters": filters,
        "active_filters": _active_filters(filters),
        "sort_options": SORT_OPTIONS,
        "filter_qs": urlencode({k: v for k, v in filters.items() if v}),
    }


def _source_overview(cfg: Config) -> list[dict]:
    """Rows for _source_chips.html."""
    return [
        {
            "id": sid,
            "label": SOURCE_LABELS.get(sid, sid),
            "enabled": enabled,
            "has_adapter": sid in ADAPTERS,
        }
        for sid, enabled in cfg.sources.items()
    ]


def _scrape_panel_context(db: Database, cfg: Config, message: str | None = None) -> dict:
    """Context for scrape.html / _scrape_panel.html (live progress included)."""
    # Before deciding whether "Şimdi tara" is disabled.
    fail_stale_runs(db)
    runs = db.list_scrape_runs(limit=20)
    running = next((run for run in runs if run["status"] == "running"), None)
    return {
        "runs": runs,
        "sources": _source_overview(cfg),
        "last_success": db.last_successful_scrape(),
        "running": running,
        "message": message,
    }


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or load_config()
    # First, before anything touches the database or spawns a scrape: an app that
    # other machines can reach must have a password. `cfg.host` is the address that
    # will really be bound (`serve --host` is applied to the config by the CLI).
    check_bind_address(cfg.host, cfg.auth_password)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        created = app.state.db.init()
        if created and cfg.seed_demo_data:
            fake.seed_demo(app.state.db)
        fail_stale_runs(app.state.db)
        # Startup catch-up only when demo data was NOT seeded (fresh production start).
        # If demo data was seeded we skip catch-up so test expectations stay stable.
        if not cfg.seed_demo_data:
            last_finished = app.state.db.last_successful_scrape()
            catchup_hours = getattr(cfg, "catch_up_hours", 20)
            running = app.state.db.get_running_run()
            if last_finished is not None and running is None:
                from datetime import datetime, timezone, timedelta
                last_dt = datetime.fromisoformat(last_finished)
                age = datetime.now(timezone.utc) - last_dt
                if age > timedelta(hours=catchup_hours):
                    try:
                        # Creates and owns the scrape_runs row; do not insert one here.
                        start_scrape_via_subprocess(
                            app.state.db, cfg, triggered_by="startup"
                        )
                    except (ScrapeConflict, NoRunnableSources, SpawnFailure):
                        pass  # another run active, no runnable sources, or failed to spawn
        yield

    app = FastAPI(
        title="InternHunt API",
        version="0.1.0",
        description=(
            "Personal internship finder. The web UI is server-rendered; every "
            "action it performs is also available as JSON here. "
            "The database also holds personal notes and application statuses."
        ),
        lifespan=lifespan,
    )
    if cfg.auth_password:
        # Outermost user middleware: it sees every request before routing.
        app.add_middleware(BasicAuthMiddleware, password=cfg.auth_password)
    app.state.config = cfg
    app.state.db = Database(cfg.db_path)

    assets = assets_dir()
    app.mount("/static", StaticFiles(directory=assets / "static"), name="static")
    app.include_router(api_router)

    templates = Jinja2Templates(directory=assets / "templates")
    templates.env.globals.update(
        status_labels=STATUS_LABELS,
        source_labels=SOURCE_LABELS,
        run_status_labels=RUN_STATUS_LABELS,
        trigger_labels=TRIGGER_LABELS,
        closing_soon_days=CLOSING_SOON_DAYS,
        static_version=_static_version(assets / "static" / "app.css"),
        config=cfg,
    )
    templates.env.filters.update(
        format_description=format_description,
        unescape_text=unescape_text,
        format_date=format_date,
        format_datetime=format_datetime,
        days_until=days_until,
        days_left_label=days_left_label,
    )
    app.state.templates = templates

    def render(request: Request, name: str, context: dict, status_code: int = 200) -> HTMLResponse:
        if context.get("listing"):
            annotate(context["listing"], app.state.config.relevance)
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest(request: Request) -> HTMLResponse:
        """Serve PWA manifest.webmanifest."""
        import json
        from fastapi.responses import JSONResponse
        with open(assets / "templates" / "manifest.webmanifest", "r", encoding="utf-8") as f:
            data = json.load(f)
        return JSONResponse(content=data, media_type="application/manifest+json")

    @app.get("/sw.js", include_in_schema=False)
    def service_worker(request: Request) -> HTMLResponse:
        """Serve service worker JavaScript."""
        from fastapi.responses import HTMLResponse
        with open(assets / "templates" / "sw.js", "r", encoding="utf-8") as f:
            content = f.read()
        return HTMLResponse(content=content, media_type="application/javascript")

    # ----------------------------------------------------------------- pages

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse("/listings", status_code=307)

    @app.get("/listings", response_class=HTMLResponse, include_in_schema=False)
    def listings_page(request: Request) -> HTMLResponse:
        filters = _ui_filters(request.query_params)
        context = _list_context(app.state.db, app.state.config, filters)
        name = "_listing_list.html" if _is_htmx(request) else "listings.html"
        return render(request, name, context)

    @app.get("/listings/{listing_id}", response_class=HTMLResponse, include_in_schema=False)
    def listing_detail(request: Request, listing_id: int) -> HTMLResponse:
        listing = app.state.db.get_listing(listing_id)
        if listing is None:
            raise HTTPException(status_code=404, detail="listing not found")
        name = "_detail.html" if _is_htmx(request) else "detail.html"
        return render(request, name, {"listing": listing})

    @app.post("/listings/{listing_id}/star", response_class=HTMLResponse, include_in_schema=False)
    async def toggle_star(request: Request, listing_id: int) -> HTMLResponse:
        """Toggle starred; returns the partial matching the HTMX target."""
        db = app.state.db
        listing = db.get_listing(listing_id)
        if listing is None:
            raise HTTPException(status_code=404, detail="listing not found")
        db.update_listing(listing_id, starred=not listing["starred"])
        if request.headers.get("hx-target") == "detail-content":
            updated = db.get_listing(listing_id)
            return render(request, "_detail.html", {"listing": updated})
        # The filter form is hx-include'd by the star button, so the list is
        # re-rendered with the filters the user is currently looking at.
        filters = _ui_filters(await request.form())
        return render(request, "_listing_list.html", _list_context(db, app.state.config, filters))

    @app.post("/listings/{listing_id}/status", response_class=HTMLResponse, include_in_schema=False)
    async def set_status(request: Request, listing_id: int) -> HTMLResponse:
        form = await request.form()
        status = str(form.get("status", ""))
        if status not in STATUSES:
            raise HTTPException(status_code=422, detail=f"invalid status: {status!r}")
        db = app.state.db
        updated = db.update_listing(listing_id, status=status)
        if updated is None:
            raise HTTPException(status_code=404, detail="listing not found")
        response = render(request, "_detail.html", {"listing": updated})
        response.headers["HX-Trigger"] = "listingsChanged"
        return response

    @app.post("/listings/{listing_id}/notes", response_class=HTMLResponse, include_in_schema=False)
    async def set_notes(request: Request, listing_id: int) -> HTMLResponse:
        form = await request.form()
        notes = str(form.get("notes", ""))
        db = app.state.db
        updated = db.update_listing(listing_id, notes=notes)
        if updated is None:
            raise HTTPException(status_code=404, detail="listing not found")
        response = render(request, "_detail.html", {"listing": updated})
        response.headers["HX-Trigger"] = "listingsChanged"
        return response

    @app.post("/listings/import-url", response_class=HTMLResponse, include_in_schema=False)
    async def import_listing_url(request: Request) -> HTMLResponse:
        """Add listing by URL (fallback). Never bypasses login/CAPTCHA walls."""
        form = await request.form()
        url = str(form.get("url", "")).strip()
        try:
            imported = fetch_listing_from_url(url)
        except ImportURLError as exc:
            return render(
                request,
                "_import_result.html",
                {"ok": False, "message": str(exc), "listing": None},
            )

        db = app.state.db
        existing = db.get_listing_by_url(imported.listing.url) or db.get_listing_by_dedupe(
            imported.listing.company, imported.listing.title, imported.listing.location
        )
        listing_id = upsert_listing(db, imported.listing, imported.source)
        listing = db.get_listing(listing_id)
        response = render(
            request,
            "_import_result.html",
            {
                "ok": True,
                "message": "Ilan eklendi." if existing is None else "Ilan mevcut kayitla birlestirildi.",
                "listing": listing,
                "created": existing is None,
            },
        )
        response.headers["HX-Trigger"] = "listingsChanged"
        return response

    @app.get("/scrape", response_class=HTMLResponse, include_in_schema=False)
    def scrape_page(request: Request) -> HTMLResponse:
        context = _scrape_panel_context(app.state.db, app.state.config)
        return render(request, "scrape.html", context)

    @app.get("/scrape/refresh", response_class=HTMLResponse, include_in_schema=False)
    def scrape_refresh(request: Request) -> HTMLResponse:
        """HTMX polling target: the panel fragment (live run progress)."""
        context = _scrape_panel_context(app.state.db, app.state.config)
        return render(request, "_scrape_panel.html", context)

    @app.post("/scrape", response_class=HTMLResponse, include_in_schema=False)
    def scrape_start(request: Request) -> HTMLResponse:
        """'Scrape now': spawn the CLI subprocess and return the fresh panel."""
        message: str | None = None
        status_code = 200
        try:
            start_scrape_via_subprocess(
                app.state.db, app.state.config, triggered_by="manual"
            )
        except ScrapeConflict as exc:
            message = f"Tarama zaten çalışıyor (çalışma #{exc.run_id})."
            status_code = 409
        except NoRunnableSources:
            message = (
                "Çalıştırılabilir kaynak yok. config.yaml içinde sources "
                "altından bir kaynak açın (youthall, kullanım şartları nedeniyle "
                "varsayılan olarak kapalıdır)."
            )
            status_code = 422
        except SpawnFailure as exc:
            message = f"Alt süreç başlatılamadı: {exc}"
            status_code = 409
        context = _scrape_panel_context(app.state.db, app.state.config, message=message)
        name = "scrape.html" if not _is_htmx(request) else "_scrape_panel.html"
        return render(request, name, context, status_code=status_code)

    @app.post("/scrape/logs/clear", response_class=HTMLResponse, include_in_schema=False)
    def scrape_clear_logs(request: Request) -> HTMLResponse:
        """Clear scrape run history (HTMX: returns refreshed panel)."""
        fail_stale_runs(app.state.db)
        deleted = app.state.db.delete_scrape_runs(keep_latest=0)
        message = f"{deleted} çalışma silindi."
        context = _scrape_panel_context(app.state.db, app.state.config, message=message)
        return render(request, "_scrape_panel.html", context)

    @app.get("/settings", response_class=HTMLResponse, include_in_schema=False)
    def settings_page(request: Request) -> HTMLResponse:
        cfg = app.state.config
        context = {"pub": cfg.to_public_dict(), "sources": _source_overview(cfg)}
        return render(request, "settings.html", context)

    return app
