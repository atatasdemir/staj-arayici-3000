"""JSON REST API routes (OpenAPI-documented under /docs).

Everything the web UI does is exposed here so a native client can use the
app later. UI pages remain server-rendered; these endpoints are the
programmatic surface.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import Response as RawResponse

from internhunt.db import Database
from internhunt.relevance import annotate, query_listings
from internhunt.import_url import ImportURLError, fetch_listing_from_url
from internhunt.scrape import (
    NoRunnableSources,
    ScrapeConflict,
    SpawnFailure,
    fail_stale_runs,
    start_scrape_via_subprocess,
    upsert_listing,
)
from internhunt.schemas import (
    ConfigOut,
    HealthOut,
    ListingImportIn,
    ListingImportOut,
    ListingListOut,
    ListingOut,
    ListingPatch,
    ScrapeRunOut,
    ScrapeStartOut,
    StatusLiteral,
)

api_router = APIRouter(prefix="/api")

CSV_COLUMNS = [
    "id", "kind", "title", "company", "location", "sources", "source_urls",
    "url", "apply_url", "posted_date", "deadline", "employment_type",
    "description", "contact_email", "contact_phone", "company_url",
    "first_seen", "last_seen", "status", "notes", "starred", "relevance",
]


def _db(request: Request) -> Database:
    return request.app.state.db


def listing_filters(
    q: Annotated[str | None, Query(description="title/company/description contains")] = None,
    source: Annotated[str | None, Query(description="source id, e.g. youthall")] = None,
    city: Annotated[str | None, Query(description="substring of location")] = None,
    status: StatusLiteral | None = None,
    new_only: Annotated[bool, Query(description="only status=new")] = False,
    since: Annotated[str | None, Query(description="only listings with first_seen since ISO timestamp")] = None,
    starred: bool | None = None,
    show_irrelevant: Annotated[
        bool,
        Query(description="also return listings the relevance filter hides (score below relevance.threshold)"),
    ] = False,
    sort: Annotated[str, Query(description="first_seen|last_seen|posted_date|deadline|title|company|relevance")]
    = "first_seen",
    order: Annotated[str, Query(description="asc|desc")] = "desc",
) -> dict:
    """Shared filter parsing for GET /api/listings and the CSV export."""
    return {
        "q": q,
        "source": source,
        "city": city,
        "status": status,
        "new_only": new_only,
        "since": since,
        "starred": starred,
        "show_irrelevant": show_irrelevant,
        "sort": sort,
        "order": order,
    }


FiltersDep = Annotated[dict, Depends(listing_filters)]


def _rules(request: Request):
    return request.app.state.config.relevance


def _get_or_404(db: Database, listing_id: int) -> dict:
    listing = db.get_listing(listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail=f"listing {listing_id} not found")
    return listing


# -------------------------------------------------------------------- listings


@api_router.get("/listings", response_model=ListingListOut, tags=["listings"])
def api_list_listings(request: Request, filters: Annotated[dict, Depends(listing_filters)]) -> dict:
    items, hidden = query_listings(_db(request), _rules(request), filters)
    return {"total": len(items), "hidden": hidden, "items": items}


@api_router.get("/listings/export", tags=["listings"])
def api_export_csv(request: Request, filters: FiltersDep) -> RawResponse:
    """CSV export of the current filtered view (UTF-8 BOM for Excel)."""
    items, _ = query_listings(_db(request), _rules(request), filters)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for item in items:
        row = []
        for column in CSV_COLUMNS:
            value = item[column]
            if column in ("sources", "source_urls"):
                value = json.dumps(value, ensure_ascii=False)
            elif column == "starred":
                value = "1" if value else "0"
            elif column == "relevance" and value is None:
                value = ""
            row.append(value if value is not None else "")
        writer.writerow(row)
    # utf-8-sig so Turkish characters survive Excel's default encoding.
    content = "\ufeff" + buffer.getvalue()
    return RawResponse(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="internhunt-listings.csv"'},
    )


@api_router.get("/listings/{listing_id}", response_model=ListingOut, tags=["listings"])
def api_get_listing(request: Request, listing_id: int) -> dict:
    return annotate(_get_or_404(_db(request), listing_id), _rules(request))


@api_router.post("/listings/import-url", response_model=ListingImportOut, tags=["listings"])
def api_import_listing_url(request: Request, payload: ListingImportIn) -> dict:
    """Fetch a single job URL and upsert it (add-by-URL fallback).

    Supports public LinkedIn job URLs (/jobs/view/...) and generic job pages that
    expose JobPosting JSON-LD or OpenGraph metadata. Never logs in and never
    bypasses CAPTCHA/auth walls; blocked/unparseable URLs return 422.
    """
    try:
        imported = fetch_listing_from_url(payload.url)
    except ImportURLError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    db = _db(request)
    existing = db.get_listing_by_url(imported.listing.url) or (
        db.get_listing_by_dedupe(imported.listing.company, imported.listing.title, imported.listing.location)
    )
    listing_id = upsert_listing(db, imported.listing, imported.source)
    listing = db.get_listing(listing_id)
    if listing is None:
        raise HTTPException(status_code=500, detail="imported listing could not be loaded")
    annotate(listing, _rules(request))
    return {"listing": listing, "source": imported.source, "created": existing is None}


@api_router.patch("/listings/{listing_id}", response_model=ListingOut, tags=["listings"])
def api_patch_listing(
    request: Request, listing_id: int, patch: ListingPatch, response: Response
) -> dict:
    db = _db(request)
    _get_or_404(db, listing_id)
    try:
        updated = db.update_listing(
            listing_id,
            status=patch.status,
            notes=patch.notes,
            starred=patch.starred,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Lets HTMX regions on the page refresh themselves (ignored by plain clients).
    response.headers["HX-Trigger"] = "listingsChanged"
    return annotate(updated, _rules(request))


# ---------------------------------------------------------------------- scrape


@api_router.get("/scrape/runs", response_model=list[ScrapeRunOut], tags=["scrape"])
def api_scrape_runs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[dict]:
    """Run history with per-source status and log rows."""
    fail_stale_runs(_db(request))
    return _db(request).list_scrape_runs(limit=limit)


@api_router.get("/scrape/runs/{run_id}", response_model=ScrapeRunOut, tags=["scrape"])
def api_scrape_run(request: Request, run_id: int) -> dict:
    fail_stale_runs(_db(request))
    run = _db(request).get_scrape_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")
    return run


@api_router.post(
    "/scrape",
    status_code=202,
    response_model=ScrapeStartOut,
    tags=["scrape"],
)
def api_start_scrape(request: Request) -> dict:
    """Start a scrape run and return immediately (202 Accepted).

    The run executes as a **separate process** (`python -m internhunt scrape`)
    - never inside the web server. Progress and logs are written to SQLite:
    poll GET /api/scrape/runs/{run_id} (or GET /api/scrape/runs) until
    `status` leaves "running". 409 when a run is already active, 422 when no
    enabled source has an adapter.
    """
    try:
        run_id = start_scrape_via_subprocess(
            _db(request), request.app.state.config, triggered_by="manual"
        )
    except ScrapeConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": str(exc), "run_id": exc.run_id},
        ) from exc
    except NoRunnableSources as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SpawnFailure as exc:
        raise HTTPException(
            status_code=500, detail=f"could not start scrape subprocess: {exc}"
        ) from exc
    return {"run_id": run_id, "status": "running"}


@api_router.post("/scrape/logs/clear", tags=["scrape"])
def api_clear_scrape_logs(request: Request, keep: int = 0) -> dict:
    """Delete scrape run history and logs.

    Keeps the latest `keep` completed runs (default 0 = clear all).
    Never deletes an actively running scrape.
    """
    db = _db(request)
    fail_stale_runs(db)
    deleted = db.delete_scrape_runs(keep_latest=keep)
    return {"deleted": deleted, "keep": keep}


# ----------------------------------------------------------------------- system


@api_router.get("/config", response_model=ConfigOut, tags=["config"])
def api_config(request: Request) -> dict:
    """Effective configuration (env vars applied). Never exposes the password."""
    return request.app.state.config.to_public_dict()


@api_router.post("/config/reminders/dismiss")
def api_dismiss_reminders(request: Request) -> dict:
    """Dismiss the reminders banner (POST from UI)."""
    request.app.state.config.clear_reminders_cache()
    return {"ok": True}


@api_router.get("/health", response_model=HealthOut, tags=["config"])
def api_health(request: Request) -> dict:
    db = _db(request)
    return {"status": "ok", "listings": db.count_listings()}
