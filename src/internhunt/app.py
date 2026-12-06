"""FastAPI application: JSON API (/api/*) + server-rendered UI (Jinja2 + HTMX).

The web server never runs Playwright or scrapers: "Scrape now" launches the
`python -m internhunt scrape` CLI as a separate subprocess (see scrape.py)
and streams progress by re-reading SQLite rows.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from internhunt import fake
from internhunt.api import api_router
from internhunt.config import Config, load_config
from internhunt.db import (
    STATUSES,
    STATUS_LABELS,
    Database,
    parse_listing_filters,
)
from internhunt.import_url import ImportURLError, fetch_listing_from_url
from internhunt.scrape import (
    NoRunnableSources,
    ScrapeConflict,
    SpawnFailure,
    start_scrape_via_subprocess,
    upsert_listing,
)
from internhunt.sources import ADAPTERS, SOURCE_LABELS

PACKAGE_DIR = Path(__file__).resolve().parent

SORT_LABELS: dict[str, str] = {
    "first_seen": "İlk görülme",
    "posted_date": "İlan tarihi",
    "deadline": "Son başvuru",
    "title": "Başlık",
    "company": "Şirket",
    "last_seen": "Son görülme",
}


def _is_htmx(request: Request) -> bool:
    """HTMX partial requests get a fragment; normal requests get a full page."""
    return request.headers.get("hx-request", "").lower() == "true"


def _sort_links(filters: dict) -> list[dict]:
    """Sort header links that preserve the current filters."""
    links = []
    for column, label in SORT_LABELS.items():
        active = filters.get("sort") == column
        order = "asc" if active and filters.get("order") == "desc" else "desc"
        params = {k: v for k, v in filters.items() if v and k not in ("sort", "order")}
        params["sort"] = column
        params["order"] = order
        links.append(
            {
                "label": label,
                "href": "/listings?" + urlencode(params),
                "active": active,
                "order": order,
            }
        )
    return links


def _list_context(db: Database, filters: dict) -> dict:
    return {
        "listings": db.list_listings(**filters),
        "filters": filters,
        "sort_links": _sort_links(filters),
        "filter_qs": urlencode({k: v for k, v in filters.items() if v}),
    }


def _scrape_panel_context(db: Database, cfg: Config, message: str | None = None) -> dict:
    """Context for scrape.html / _scrape_panel.html (live progress included)."""
    runs = db.list_scrape_runs(limit=20)
    running = next((run for run in runs if run["status"] == "running"), None)
    return {
        "runs": runs,
        "sources": [
            {
                "id": sid,
                "label": SOURCE_LABELS.get(sid, sid),
                "enabled": enabled,
                "has_adapter": sid in ADAPTERS,
            }
            for sid, enabled in cfg.sources.items()
        ],
        "last_success": db.last_successful_scrape(),
        "running": running,
        "message": message,
    }


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or load_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        created = app.state.db.init()
        if created and cfg.seed_demo_data:
            fake.seed_demo(app.state.db)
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
    app.state.config = cfg
    app.state.db = Database(cfg.db_path)

    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")
    app.include_router(api_router)

    templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
    templates.env.globals.update(
        status_labels=STATUS_LABELS,
        source_labels=SOURCE_LABELS,
        config=cfg,
    )
    app.state.templates = templates

    def render(request: Request, name: str, context: dict, status_code: int = 200) -> HTMLResponse:
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    # ----------------------------------------------------------------- pages

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse("/listings", status_code=307)

    @app.get("/listings", response_class=HTMLResponse, include_in_schema=False)
    def listings_page(request: Request) -> HTMLResponse:
        filters = parse_listing_filters(request.query_params)
        context = _list_context(app.state.db, filters)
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
        filters = parse_listing_filters(await request.form())
        return render(request, "_listing_list.html", _list_context(db, filters))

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

    @app.get("/settings", response_class=HTMLResponse, include_in_schema=False)
    def settings_page(request: Request) -> HTMLResponse:
        return render(request, "settings.html", {"pub": app.state.config.to_public_dict()})

    return app
