"""Common source adapter interface and polite HTTP helpers.

Every adapter implements `search(keywords, locations) -> list[Listing]` and
lives in its own module under `sources/`. Shared behaviour lives here:

- a normal browser User-Agent (never a bot signature),
- randomized delays between requests (config delay_seconds min/max),
- retries with exponential backoff + jitter for 429/5xx/network errors,
- `SourceError` so one source's failure can be recorded without crashing
  the run (the engine in `scrape.py` isolates sources from each other).
"""

from __future__ import annotations

import random
import re
import time
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

import httpx

# A normal desktop browser fingerprint; sites treat this as a regular visitor.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}


class SourceError(RuntimeError):
    """A scrape failure for one source; recorded in scrape_sources.error."""


class HttpStatusError(SourceError):
    """A request ended by its response status, available as `status_code`."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def keyword_hit(needles: list[str], text: str) -> bool:
    """Advisory keyword match: True when no filter is set or a needle matches.

    Used by adapters that read a *dedicated* category page (all items are
    already internships), where a hard keyword match would hide legitimate
    listings whose title simply does not repeat the search term.
    """
    if not needles:
        return True
    hay = (text or "").casefold()
    return any(needle in hay for needle in needles)


# Regex for each internship signal, matched against folded text (see _fold).
# All are anchored at a word start; "intern" must also end as a word, so
# "International", "Internal" and "Internet" do not count.
_SIGNAL_PATTERNS: dict[str, str] = {
    "staj": r"staj\w*",  # also stajyer, staji, stajlari, ...
    "intern": r"intern(?:s|ships?)?\b",
    "working student": r"working student",
    "co-op": r"co[- ]op\b",
    "long-term": r"long-term\b",
    "aday mühendis": r"aday muhendis\w*",
    "yetenek programı": r"yetenek programi\w*",
    "uzun dönem": r"uzun donem",
}

INTERNSHIP_SIGNALS: tuple[str, ...] = (
    "staj",
    "intern",
    "working student",
    "co-op",
    "aday mühendis",
    "yetenek programı",
    "uzun dönem",
)


def _fold(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value or "")
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().replace("\u0131", "i").split())


def has_internship_signal(
    *texts: str, signals: tuple[str, ...] = INTERNSHIP_SIGNALS
) -> bool:
    """True when any of the texts contains one of `signals` as a word."""
    pattern = r"\b(?:" + "|".join(_SIGNAL_PATTERNS[s] for s in signals) + ")"
    return any(re.search(pattern, _fold(text)) for text in texts)


@dataclass(slots=True)
class Listing:
    """One listing exactly as the adapter found it (no DB concerns here)."""

    title: str
    company: str = ""
    location: str = ""
    url: str = ""
    apply_url: str = ""
    posted_date: str | None = None
    deadline: str | None = None
    employment_type: str = ""
    description: str = ""
    contact_email: str = ""
    contact_phone: str = ""
    company_url: str = ""
    kind: str = "listing"


class HttpClient:
    """Polite HTTP client: browser headers, randomized delays, retry/backoff.

    `sleep` and `rng` are injectable so tests run instantly and deterministically.
    """

    def __init__(
        self,
        delay_min: float = 1.5,
        delay_max: float = 4.0,
        *,
        sleep: Callable[[float], None] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 20.0,
        max_attempts: int = 3,
    ) -> None:
        self._sleep = sleep if sleep is not None else time.sleep
        self._rng = random.Random()
        self._delay_min = delay_min
        self._delay_max = delay_max
        self._max_attempts = max_attempts
        self._client = httpx.Client(
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            timeout=timeout,
            transport=transport,
        )

    def _polite_pause(self, delay: tuple[float, float] | None = None) -> None:
        low, high = delay if delay is not None else (self._delay_min, self._delay_max)
        self._sleep(self._rng.uniform(low, high))

    @staticmethod
    def _retry_after_seconds(response: httpx.Response) -> float | None:
        raw = response.headers.get("Retry-After")
        if raw and raw.strip().isdigit():
            return min(float(raw.strip()), 60.0)
        return None

    def get(
        self,
        url: str,
        *,
        params: list[tuple[str, str]] | None = None,
        delay: tuple[float, float] | None = None,
        no_retry: frozenset[int] = frozenset(),
    ) -> httpx.Response:
        """GET with delays before every attempt and backoff on retryable failures.

        Raises SourceError when all attempts fail (or on a non-retryable 4xx).
        `delay` replaces the client's (min, max) pause for this request. A status
        in `no_retry` raises HttpStatusError at once, even if normally retried.
        """
        last_problem = "unknown error"
        for attempt in range(1, self._max_attempts + 1):
            self._polite_pause(delay)
            try:
                response = self._client.get(url, params=params)
            except httpx.HTTPError as exc:
                last_problem = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code in no_retry:
                    raise HttpStatusError(
                        f"HTTP {response.status_code} for {url}", response.status_code
                    )
                if response.status_code == 429 or response.status_code >= 500:
                    last_problem = f"HTTP {response.status_code}"
                    retry_after = self._retry_after_seconds(response)
                    if attempt < self._max_attempts:
                        backoff = (2.0 ** (attempt - 1)) + self._rng.uniform(0.0, 0.5)
                        self._sleep(max(backoff, retry_after or 0.0))
                        continue
                elif response.status_code >= 400:
                    # Other client errors (404, 403, ...) will not improve on retry.
                    raise HttpStatusError(
                        f"HTTP {response.status_code} for {url}", response.status_code
                    )
                else:
                    return response
            if attempt < self._max_attempts:
                backoff = (2.0 ** (attempt - 1)) + self._rng.uniform(0.0, 0.5)
                self._sleep(backoff)
        raise SourceError(f"{url}: {last_problem} after {self._max_attempts} attempts")

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


class SourceAdapter(ABC):
    """One module per source; a new source must only mean a new adapter."""

    id: str = ""
    # An adapter sets this to True during search() when its result cannot be
    # used as evidence that previously seen listings are gone (no expiry).
    skip_expiry: bool = False

    def __init__(
        self,
        http: HttpClient,
        log: Callable[..., None] | None = None,
    ) -> None:
        self.http = http
        # log(message, level="info") writes to scrape_logs for this source.
        self.log = log if log is not None else (lambda message, level="info": None)

    @abstractmethod
    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        """Return listings matching the configured keywords/locations."""

    def close(self) -> None:
        self.http.close()
