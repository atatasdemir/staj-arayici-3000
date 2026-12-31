"""FastAPI application: the server-rendered UI (Jinja2 + HTMX).

The web server never runs Playwright or scrapers: "Scrape now" launches the
`python -m internhunt scrape` CLI as a separate subprocess (see scrape.py)
and streams progress by re-reading SQLite rows.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import FormData

from internhunt import __version__, fake
from internhunt.config import PACKAGE_DIR, Config, load_config
from internhunt.db import (
    STATUSES,
    STATUS_LABELS,
    Database,
    parse_listing_filters,
)
from internhunt.export import listings_csv
from internhunt.formatting import (
    days_left_label,
    days_until,
    format_date,
    format_datetime,
    format_description,
    is_recent,
    unescape_text,
)
from internhunt.import_url import ImportURLError, fetch_listing_from_url, store_imported
from internhunt.relevance import annotate, query_listings
from internhunt.sections import CLOSING_SOON_DAYS, FRESH_DAYS, group_listings
from internhunt.scrape import (
    NoRunnableSources,
    ScrapeConflict,
    SpawnFailure,
    fail_stale_runs,
    start_scrape_via_subprocess,
)
from internhunt.security import BasicAuthMiddleware, SameOriginMiddleware, check_bind_address
from internhunt.sources import ADAPTERS, SOURCE_LABELS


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

# Cards in these states have a "Gizle" button, and its undo goes back to them.
RESTORABLE_STATUSES: tuple[str, ...] = ("new", "saved")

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


async def _read_form(request: Request) -> FormData:
    return await request.form()


# Lets a plain `def` route receive the form. FastAPI runs those in worker
# threads, so SQLite and the slow fetch of an imported URL never freeze the
# event loop (and with it every other page). Don't make these routes `async`.
FormDep = Annotated[FormData, Depends(_read_form)]


def _is_htmx(request: Request) -> bool:
    """HTMX partial requests get a fragment; normal requests get a full page."""
    return request.headers.get("hx-request", "").lower() == "true"


def _static_version(path: Path) -> str:
    """Cache-busting tag for app.css, so new markup never meets an old stylesheet."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10] if path.is_file() else "0"


def _ui_filters(params) -> dict:
    """parse_listing_filters(), plus what only the page's form sends.

    That is the dropdown's combined "column:order" sort.
    """
    filters = parse_listing_filters(params)
    column, separator, order = filters["sort"].partition(":")
    if separator:
        filters["sort"], filters["order"] = column, order
    return filters


def _unsaved_notes(form: FormData) -> str | None:
    """The note box, sent along by the save and status controls of the detail page.

    Both replace the whole page part, so a note being typed would be lost.
    None (no note box in this form) leaves the stored note alone.
    """
    notes = form.get("notes")
    return notes if isinstance(notes, str) else None


def _active_filters(filters: dict) -> list[str]:
    """Human-readable names of the filters narrowing the current list."""
    active = [
        f"“{filters['q']}”" if filters["q"] else "",
        *(SOURCE_LABELS.get(source, source) for source in filters["source"]),
        filters["city"],
        STATUS_LABELS.get(filters["status"], filters["status"]) if filters["status"] else "",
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
        "filter_qs": urlencode({k: v for k, v in filters.items() if v}, doseq=True),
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


def _catch_up_if_stale(db: Database, cfg: Config) -> None:
    """Start a scrape when the last one is too old (the PC was off at the scheduled time).

    A partial run counts: otherwise one source that keeps failing would make
    every app start scrape all the others again, LinkedIn included. A run of just
    one source does not, unless only one is enabled.
    """
    enabled = sum(1 for sid, on in cfg.sources.items() if on and sid in ADAPTERS)
    last_finished = db.last_completed_scrape(min_sources=min(enabled, 2))
    if last_finished is None or db.get_running_run() is not None:
        return
    age = datetime.now(timezone.utc) - datetime.fromisoformat(last_finished)
    if age <= timedelta(hours=cfg.catch_up_hours):
        return
    try:
        # Creates and owns the scrape_runs row; do not insert one here.
        start_scrape_via_subprocess(db, cfg, triggered_by="startup")
    except (ScrapeConflict, NoRunnableSources, SpawnFailure):
        pass  # another run active, no runnable sources, or failed to spawn


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or load_config()
    # First, before anything touches the database or spawns a scrape: an app that
    # other machines can reach must have a password. `cfg.host` is the address that
    # will really be bound (`serve --host` is applied to the config by the CLI).
    check_bind_address(cfg.host, cfg.auth_password)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = app.state.db
        created = db.init()
        if created and cfg.seed_demo_data:
            fake.seed_demo(db)
        fail_stale_runs(db)
        if not cfg.seed_demo_data:  # demo data must stay as seeded
            _catch_up_if_stale(db, cfg)
        yield

    # No /openapi.json, which also turns /docs off: there is no API to describe.
    app = FastAPI(title="InternHunt", openapi_url=None, lifespan=lifespan)
    if cfg.auth_password:
        # Sees every request before routing.
        app.add_middleware(BasicAuthMiddleware, password=cfg.auth_password)
    app.add_middleware(SameOriginMiddleware, loopback_only=not cfg.auth_password)
    app.state.config = cfg
    app.state.db = Database(cfg.db_path)

    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")

    templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
    templates.env.globals.update(
        status_labels=STATUS_LABELS,
        source_labels=SOURCE_LABELS,
        run_status_labels=RUN_STATUS_LABELS,
        trigger_labels=TRIGGER_LABELS,
        closing_soon_days=CLOSING_SOON_DAYS,
        static_version=_static_version(PACKAGE_DIR / "static" / "app.css"),
        recent_badge_days=FRESH_DAYS,
        restorable_statuses=RESTORABLE_STATUSES,
        config=cfg,
        app_version=__version__,
    )
    templates.env.filters.update(
        format_description=format_description,
        unescape_text=unescape_text,
        format_date=format_date,
        format_datetime=format_datetime,
        days_until=days_until,
        days_left_label=days_left_label,
        is_recent=is_recent,
    )
    app.state.templates = templates

    def render(request: Request, name: str, context: dict, status_code: int = 200) -> HTMLResponse:
        if context.get("listing"):
            annotate(context["listing"], app.state.config.relevance)
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    def render_changed_listing(request: Request, updated: dict | None) -> HTMLResponse:
        """The detail partial after an edit; also tells the list to refresh itself."""
        if updated is None:
            raise HTTPException(status_code=404, detail="listing not found")
        response = render(request, "_detail.html", {"listing": updated})
        response.headers["HX-Trigger"] = "listingsChanged"
        return response

    @app.get("/manifest.webmanifest")
    def manifest() -> JSONResponse:
        text = (PACKAGE_DIR / "templates" / "manifest.webmanifest").read_text(encoding="utf-8")
        return JSONResponse(json.loads(text), media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker() -> HTMLResponse:
        text = (PACKAGE_DIR / "templates" / "sw.js").read_text(encoding="utf-8")
        return HTMLResponse(text, media_type="application/javascript")

    @app.get("/api/health")
    def health() -> dict:
        """Read by a second start, to tell whose copy already uses the port."""
        db = app.state.db
        return {
            "status": "ok",
            "version": __version__,
            "db_path": str(db.db_path),
            "listings": db.count_listings(),
        }

    @app.get("/api/listings/export")
    def export_csv(request: Request) -> Response:
        """The current filtered view as a CSV file."""
        filters = _ui_filters(request.query_params)
        listings, _hidden = query_listings(app.state.db, app.state.config.relevance, filters)
        return Response(
            listings_csv(listings),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="internhunt-listings.csv"'},
        )

    # ----------------------------------------------------------------- pages

    @app.get("/")
    def index() -> RedirectResponse:
        return RedirectResponse("/listings", status_code=307)

    @app.get("/listings", response_class=HTMLResponse)
    def listings_page(request: Request) -> HTMLResponse:
        filters = _ui_filters(request.query_params)
        context = _list_context(app.state.db, app.state.config, filters)
        name = "_listing_list.html" if _is_htmx(request) else "listings.html"
        response = render(request, name, context)
        # The page and its HTMX fragment share this URL. Without this, the Back
        # button can show the cached bare fragment, or a list from before an edit.
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "HX-Request"
        return response

    @app.get("/listings/{listing_id}", response_class=HTMLResponse)
    def listing_detail(request: Request, listing_id: int) -> HTMLResponse:
        listing = app.state.db.get_listing(listing_id)
        if listing is None:
            raise HTTPException(status_code=404, detail="listing not found")
        name = "_detail.html" if _is_htmx(request) else "detail.html"
        return render(request, name, {"listing": listing})

    def render_list(request: Request, form: FormData, hidden: dict | None = None) -> HTMLResponse:
        """The list partial for the filters sent along; `hidden` offers an undo."""
        context = _list_context(app.state.db, app.state.config, _ui_filters(form))
        return render(request, "_listing_list.html", {**context, "just_hidden": hidden})

    @app.post("/listings/{listing_id}/hide", response_class=HTMLResponse)
    def hide_listing(request: Request, listing_id: int, form: FormDep) -> HTMLResponse:
        """The "Gizle" button of a card."""
        listing = app.state.db.get_listing(listing_id)
        if listing is None:
            raise HTTPException(status_code=404, detail="listing not found")
        if listing["status"] not in RESTORABLE_STATUSES:
            return render_list(request, form)  # changed in another tab since
        app.state.db.update_listing(listing_id, status="ignored")
        return render_list(request, form, hidden=listing)

    @app.post("/listings/{listing_id}/unhide", response_class=HTMLResponse)
    def unhide_listing(request: Request, listing_id: int, form: FormDep) -> HTMLResponse:
        """Undo "Gizle". `was` is the status before; the filter form owns `status`."""
        listing = app.state.db.get_listing(listing_id)
        if listing is None:
            raise HTTPException(status_code=404, detail="listing not found")
        if listing["status"] == "ignored":
            was = str(form.get("was", ""))
            app.state.db.update_listing(
                listing_id, status=was if was in RESTORABLE_STATUSES else "new"
            )
        return render_list(request, form)

    @app.post("/listings/{listing_id}/status", response_class=HTMLResponse)
    def set_status(request: Request, listing_id: int, form: FormDep) -> HTMLResponse:
        status = str(form.get("status", ""))
        if status not in STATUSES:
            raise HTTPException(status_code=422, detail=f"invalid status: {status!r}")
        updated = app.state.db.update_listing(
            listing_id, status=status, notes=_unsaved_notes(form)
        )
        return render_changed_listing(request, updated)

    @app.post("/listings/{listing_id}/notes", response_class=HTMLResponse)
    def set_notes(request: Request, listing_id: int, form: FormDep) -> HTMLResponse:
        updated = app.state.db.update_listing(listing_id, notes=str(form.get("notes", "")))
        return render_changed_listing(request, updated)

    @app.post("/listings/import-url", response_class=HTMLResponse)
    def import_listing_url(request: Request, form: FormDep) -> HTMLResponse:
        """Add listing by URL (fallback). Never bypasses login/CAPTCHA walls."""
        url = str(form.get("url", "")).strip()
        try:
            imported = fetch_listing_from_url(url)
        except ImportURLError as exc:
            return render(
                request,
                "_import_result.html",
                {"ok": False, "message": str(exc), "listing": None},
            )

        listing, created = store_imported(app.state.db, imported)
        response = render(
            request,
            "_import_result.html",
            {
                "ok": True,
                "message": "İlan eklendi." if created else "Bu ilan zaten kayıtlı.",
                "listing": listing,
                "created": created,
            },
        )
        response.headers["HX-Trigger"] = "listingsChanged"
        return response

    @app.get("/scrape", response_class=HTMLResponse)
    def scrape_page(request: Request) -> HTMLResponse:
        context = _scrape_panel_context(app.state.db, app.state.config)
        return render(request, "scrape.html", context)

    @app.get("/scrape/refresh", response_class=HTMLResponse)
    def scrape_refresh(request: Request) -> HTMLResponse:
        """HTMX polling target: the panel fragment (live run progress)."""
        context = _scrape_panel_context(app.state.db, app.state.config)
        return render(request, "_scrape_panel.html", context)

    @app.post("/scrape", response_class=HTMLResponse)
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
                "Açık kaynak yok. config.yaml içindeki sources bölümünden en az "
                "bir kaynak aç ve uygulamayı yeniden başlat."
            )
            status_code = 422
        except SpawnFailure as exc:
            message = f"Tarama başlatılamadı: {exc}"
            status_code = 409
        context = _scrape_panel_context(app.state.db, app.state.config, message=message)
        if _is_htmx(request):
            # HTMX ignores the body of an error response, and with it the message.
            return render(request, "_scrape_panel.html", context)
        return render(request, "scrape.html", context, status_code=status_code)

    @app.post("/scrape/logs/clear", response_class=HTMLResponse)
    def scrape_clear_logs(request: Request) -> HTMLResponse:
        """Clear scrape run history (HTMX: returns refreshed panel)."""
        fail_stale_runs(app.state.db)
        deleted = app.state.db.delete_scrape_runs(keep_latest=0)
        message = f"{deleted} çalışma silindi. Son tam tarama, açılıştaki otomatik tarama için saklanır."
        context = _scrape_panel_context(app.state.db, app.state.config, message=message)
        return render(request, "_scrape_panel.html", context)

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        cfg = app.state.config
        context = {"pub": cfg.to_public_dict(), "sources": _source_overview(cfg)}
        return render(request, "settings.html", context)

    return app
