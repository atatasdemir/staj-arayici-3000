"""Generic career-page watcher.

Reads a configurable list of ``{name, url, optional css_selector or json_url}`` entries
from ``config.yaml``. On each scrape run it fetches every page, extracts
target text, hashes it, and records a ``page_change`` listing when the
hash differs from the last stored value.

- A page whose text is loaded by JavaScript has nothing to read in its HTML. If
  the site serves that text as JSON, ``json_url`` names it: it is read instead,
  while the listing still links to ``url``.
- Per-URL errors are isolated: one failing company never aborts the rest.
- ``first_seen`` drives "new since last run"; statuses ``applied/interview/rejected``
  are protected; ``kind='page_change'`` exempt from expiry rules.
- Never deletes listings; only creates ``page_change`` entries on hash
  difference.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from html import unescape

from bs4 import BeautifulSoup

from internhunt.sources.base import HttpClient, Listing, SourceAdapter, SourceError
from internhunt.text import strip_diacritics

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _norm(value: str) -> str:
    """Normalize diacritics for stable hashing (changing this needs a new _HASH_VERSION)."""
    return strip_diacritics(value).casefold().strip()


def _clean_text(raw: str) -> str:
    return re.sub(r"<[^>]+>", "", unescape(raw)).strip()


# Never visible to a reader, and often different on every request (CSRF tokens,
# Nuxt/Next.js hydration JSON, ...), so they must not reach the hash or the diff.
_NON_CONTENT_TAGS = ("script", "style", "noscript", "template", "svg")

# Prefix of stored hashes. Bump it whenever text extraction changes: state from
# an older version is then re-baselined silently instead of reported as a change.
_HASH_VERSION = "v2:"


def _strip_non_content(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(_NON_CONTENT_TAGS):
        tag.decompose()
    return str(soup)


def _page_hash(text: str) -> str:
    """SHA-256 of the normalized page text, independent of line order.

    Lines are sorted because some sites (TUSAS) shuffle their cards on every
    request; `_compute_diff` is order-insensitive for the same reason.
    """
    lines = (" ".join(line.split()) for line in _norm(text).splitlines())
    normalized = "\n".join(sorted(line for line in lines if line))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _json_html(raw: str, locale: str = "tr") -> str:
    """The ``title`` and ``html`` texts of a CMS JSON answer, as one HTML string.

    Objects carrying another ``locale`` are left out: a changed Arabic
    translation says nothing about the internship.
    """
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SourceError("json_url did not return JSON") from exc
    parts: list[str] = []

    def walk(node) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict) and node.get("locale", locale) == locale:
            for key in ("title", "html"):
                if isinstance(node.get(key), str):
                    # One line per block element, so a change shows up as one line.
                    parts.append(re.sub(r"(<br\s*/?>|</(?:p|li|h\d|tr)>)", r"\1\n", node[key]))
            for value in node.values():
                walk(value)

    walk(data)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class PageWatcherAdapter(SourceAdapter):
    id = "pagewatcher"

    def __init__(
        self,
        http: HttpClient,
        log: Callable[..., None] | None = None,
        watchers: list[dict] | None = None,
        db=None,
    ) -> None:
        super().__init__(http, log=log)
        # watchers = [{"name": str, "url": str, "css_selector": str | None,
        #              "json_url": str | None}, ...]
        self.watchers = watchers or []
        # Pages that changed: (url, hash, text), saved by after_store().
        self._changed: list[tuple[str, str, str]] = []
        self.db = db

    # -- search (satisfy interface; pagewatcher does not keyword-search) --

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not self.watchers:
            self.log("no watchers configured (config: watchers)", "warning")
            return []

        if not self.db:
            raise SourceError("pagewatcher: db not provided to adapter")

        self._changed = []
        results: list[Listing] = []
        errors: list[str] = []

        for entry in self.watchers:
            name = entry.get("name", "unknown")
            url = entry.get("url", "")
            css_selector = entry.get("css_selector")
            json_url = entry.get("json_url")
            if not url:
                continue

            try:
                listing = self.watch_one(name, url, css_selector, json_url)
                if listing:
                    results.append(listing)
            except SourceError as exc:
                errors.append(f"{name}: {exc}")
                self.report_problem(f"watch {name} failed: {exc}")

        if errors and len(errors) == len(self.watchers):
            raise SourceError(f"all {len(self.watchers)} watched URLs failed: {'; '.join(errors)}")

        return results

    def after_store(self) -> None:
        """Save the new page states only now: a run that dies earlier reports the change again."""
        for state in self._changed:
            self.db.upsert_pagewatcher_state(*state)
        self._changed = []

    # -- per-URL watching ---------------------------------------------------

    def watch_one(
        self, name: str, url: str, css_selector: str | None, json_url: str | None = None
    ) -> Listing | None:
        """Watch a single URL and return a page_change listing if content changed."""
        raw = self.http.get(json_url or url).text
        html = _strip_non_content(_json_html(raw) if json_url else raw)

        text = self._extract_text(html, css_selector)
        if not text.strip():
            raise SourceError("no readable text on the page; changes cannot be detected")

        current_hash = _HASH_VERSION + _page_hash(text)

        stored = self.db.get_pagewatcher_state(url)
        if stored and stored[0] == current_hash:
            return None
        if not stored or not stored[0].startswith(_HASH_VERSION):
            # First visit, or the text extraction changed: this is the baseline.
            self.db.upsert_pagewatcher_state(url, current_hash, text)
            if stored:
                self.log(f"watch {name}: text extraction changed, baseline reset", "info")
            return None
        self._changed.append((url, current_hash, text))
        return Listing(
            title=f"Page changed: {name}",
            company=name,
            url=url,
            description=self._compute_diff(stored[1], text),
            kind="page_change",
        )

    @staticmethod
    def _extract_text(html: str, css_selector: str | None) -> str:
        """The watched text: the selected element, else the body, else everything.

        The selector match is a naive regex on its first word, so it should
        target a single simple element. A selector that matches nothing gives "".
        """
        if css_selector:
            match = re.search(
                rf"<[^>]*{re.escape(css_selector.split()[0])}[^>]*>([\s\S]*?)</[^>]+>", html
            )
            return _clean_text(match.group(1)) if match else ""
        match = re.search(r"<body[^>]*>([\s\S]*?)</body>", html)
        return _clean_text(match.group(1) if match else html)

    @staticmethod
    def _compute_diff(old_text: str, new_text: str) -> str:
        """Simple diff showing what changed."""
        old_lines = old_text.splitlines()
        new_lines = new_text.splitlines()
        old_set, new_set = set(old_lines), set(new_lines)
        added = [line for line in new_lines if line not in old_set]
        removed = [line for line in old_lines if line not in new_set]
        parts = []
        if added:
            parts.append("Added:\n" + "\n".join(added[:20]))
        if removed:
            parts.append("Removed:\n" + "\n".join(removed[:20]))
        return "\n\n".join(parts) if parts else "(content changed)"


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------

__all__ = [
    "PageWatcherAdapter",
    "_norm",
    "_clean_text",
    "_page_hash",
]
