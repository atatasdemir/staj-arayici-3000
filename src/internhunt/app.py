"""FastAPI application: JSON API (/api/*) + server-rendered UI (Jinja2 + HTMX).

The web server never runs Playwright or scrapers — "Scrape now" will launch
the `python -m internhunt scrape` CLI as a separate subprocess in milestone 2.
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
from internhunt.sources import SOURCE_LABELS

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

    def render(request: Request, name: str, context: dict) -> HTMLResponse:
        return templates.TemplateResponse(request, name, context)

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

    @app.get("/scrape", response_class=HTMLResponse, include_in_schema=False)
    def scrape_page(request: Request) -> HTMLResponse:
        cfg = app.state.config
        sources = [
            {"id": sid, "label": SOURCE_LABELS.get(sid, sid), "enabled": enabled}
            for sid, enabled in cfg.sources.items()
        ]
        context = {
            "runs": app.state.db.list_scrape_runs(limit=20),
            "sources": sources,
            "last_success": app.state.db.last_successful_scrape(),
        }
        return render(request, "scrape.html", context)

    @app.get("/settings", response_class=HTMLResponse, include_in_schema=False)
    def settings_page(request: Request) -> HTMLResponse:
        return render(request, "settings.html", {"pub": app.state.config.to_public_dict()})

    return app
