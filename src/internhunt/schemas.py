"""Pydantic schemas for the JSON REST API (OpenAPI documentation)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

StatusLiteral = Literal[
    "new", "saved", "applied", "interview", "rejected", "ignored", "expired"
]
KindLiteral = Literal["listing", "page_change"]


class ListingOut(BaseModel):
    model_config = {"from_attributes": True}

    id: int
    kind: KindLiteral
    title: str
    company: str
    location: str
    sources: list[str]
    source_urls: list[str]
    url: str
    apply_url: str
    posted_date: str | None = None
    deadline: str | None = None
    employment_type: str
    description: str
    contact_email: str
    contact_phone: str
    company_url: str
    first_seen: str
    last_seen: str
    status: StatusLiteral
    notes: str
    starred: bool
    relevance: int | None = Field(
        default=None,
        description="Fit for a mechanical engineering summer internship (relevance.py); null for page changes",
    )
    relevance_reasons: list[str] = Field(default_factory=list, description="Matched terms and their weights")
    relevant: bool = Field(
        default=True,
        description="False when the default listing view hides it (score below relevance.threshold)",
    )


class ListingListOut(BaseModel):
    total: int
    hidden: int = Field(default=0, description="Listings hidden as irrelevant (see show_irrelevant)")
    items: list[ListingOut]


class ListingPatch(BaseModel):
    """Partial update; only the provided fields change."""

    status: StatusLiteral | None = None
    notes: str | None = None
    starred: bool | None = None


class ListingImportIn(BaseModel):
    """Import a single job listing by pasting its URL."""

    url: str = Field(..., min_length=1, description="Public job URL (LinkedIn /jobs/view/... or any page with JobPosting JSON-LD/OpenGraph)")


class ListingImportOut(BaseModel):
    listing: ListingOut
    source: str = Field(description="Source recorded for the imported listing (e.g. linkedin, manual)")
    created: bool = Field(description="True when a new row was inserted; false when merged into an existing listing")


class ScrapeSourceOut(BaseModel):
    source: str
    status: str
    listings_found: int
    error: str
    started_at: str | None = None
    finished_at: str | None = None


class ScrapeLogOut(BaseModel):
    source: str | None = None
    level: str
    message: str
    created_at: str


class ScrapeRunOut(BaseModel):
    id: int
    triggered_by: str
    status: str
    started_at: str
    finished_at: str | None = None
    sources: list[ScrapeSourceOut] = []
    logs: list[ScrapeLogOut] = []


class ScrapeStartOut(BaseModel):
    """POST /api/scrape response: the run row to poll for progress."""

    run_id: int
    status: str = "running"


class ConfigOut(BaseModel):
    """Effective configuration. The password itself is never exposed."""

    keywords: list[str]
    cities: list[str]
    reminders: list[dict]
    db_path: str
    catch_up_hours: int
    host: str
    port: int
    delay_seconds: dict[str, float]
    max_workers: int
    auth_configured: bool
    sources: dict[str, bool]
    youthside_slugs: list[str]
    kockariyerim_companies: list[str] = Field(default_factory=list)
    hirex_orgs: list[str] = Field(default_factory=list)
    hrpeak_sites: list[str] = Field(default_factory=list)
    watchers: list[dict]
    seed_demo_data: bool
    relevance: dict = Field(default_factory=dict, description="Relevance filter: enabled, threshold")
    kariyernet: dict = Field(default_factory=dict, description="Kariyer.net pacing: searches per run, cooldown, expiry")
    linkedin: dict = Field(default_factory=dict, description="LinkedIn pacing: searches per run, delays, cooldown, posting age")
    config_path: str | None = None
    warnings: list[str] = Field(default_factory=list, description="Unknown settings in config.yaml")
    unlisted_sources: list[str] = Field(
        default_factory=list, description="Sources that are off because config.yaml does not name them"
    )


class HealthOut(BaseModel):
    status: str
    version: str
    db_path: str = Field(description="Tells two running copies of the app apart")
    listings: int = Field(description="Number of listings currently stored")
