"""SQLite layer: WAL mode, listings schema, scrape status/log tables.

The web server and the scraper are separate processes sharing one database
file, and both use it from several threads (FastAPI's sync handlers; the
scraper's per-source workers writing logs and page-watcher baselines). Every
operation opens its own short-lived connection in the calling thread, so no
connection is ever shared between threads. WAL lets readers run alongside the
writer, and busy_timeout makes competing writers wait instead of failing with
"database is locked".
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Sequence

from internhunt.repairs import run_repairs
from internhunt.text import fold

# Folded country-level locations; see _in_city().
_NO_CITY = frozenset({"", "tr", "tur", "turkey", "turkiye"})

STATUSES: tuple[str, ...] = (
    "new",
    "saved",
    "applied",
    "interview",
    "rejected",
    "ignored",
    "expired",
)

STATUS_LABELS: dict[str, str] = {
    "new": "Yeni",
    "saved": "Kaydedildi",
    "applied": "Başvuruldu",
    "interview": "Görüşme",
    "rejected": "Reddedildi",
    "ignored": "Görmezden gelindi",
    "expired": "Süresi doldu",
}

# Columns that list_listings() may sort by (anything else falls back to first_seen).
SORTABLE_COLUMNS: frozenset[str] = frozenset(
    {"first_seen", "last_seen", "posted_date", "deadline", "title", "company"}
)

_JSON_FIELDS = ("sources", "source_urls")

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'listing'
        CHECK (kind IN ('listing', 'page_change')),
    title TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    sources TEXT NOT NULL DEFAULT '[]',
    source_urls TEXT NOT NULL DEFAULT '[]',
    url TEXT NOT NULL DEFAULT '',
    apply_url TEXT NOT NULL DEFAULT '',
    posted_date TEXT,
    deadline TEXT,
    employment_type TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    contact_email TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    company_url TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new'
        CHECK (status IN ('new','saved','applied','interview','rejected','ignored','expired')),
    notes TEXT NOT NULL DEFAULT '',
    starred INTEGER NOT NULL DEFAULT 0 CHECK (starred IN (0, 1))
);

-- Cross-source merge key: normalized company|title|location.
CREATE UNIQUE INDEX IF NOT EXISTS ux_listings_dedupe_key ON listings(dedupe_key);
-- Same URL is never stored twice (partial: empty URLs are allowed).
CREATE UNIQUE INDEX IF NOT EXISTS ux_listings_url ON listings(url) WHERE url <> '';
CREATE INDEX IF NOT EXISTS ix_listings_status ON listings(status);
CREATE INDEX IF NOT EXISTS ix_listings_first_seen ON listings(first_seen);

-- Per-URL page watcher state: last hash and extracted text for change detection.
CREATE TABLE IF NOT EXISTS pagewatchers (
    url TEXT PRIMARY KEY,
    last_hash TEXT NOT NULL DEFAULT '',
    last_text TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

-- Small per-source key/value state that must survive between scrape runs
-- (e.g. LinkedIn's search history and rate-limit cooldown).
CREATE TABLE IF NOT EXISTS source_state (
    source TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source, key)
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    triggered_by TEXT NOT NULL
        CHECK (triggered_by IN ('manual', 'scheduled', 'startup', 'demo')),
    status TEXT NOT NULL
        CHECK (status IN ('running', 'success', 'partial', 'failed')),
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS scrape_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'success', 'failed', 'skipped')),
    listings_found INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    finished_at TEXT,
    UNIQUE (run_id, source)
);

CREATE TABLE IF NOT EXISTS scrape_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
    source TEXT,
    level TEXT NOT NULL DEFAULT 'info' CHECK (level IN ('info', 'warning', 'error')),
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_scrape_logs_run ON scrape_logs(run_id);
CREATE INDEX IF NOT EXISTS ix_scrape_runs_started ON scrape_runs(started_at);
"""


def utcnow() -> str:
    """ISO-8601 UTC timestamp; lexicographic order equals chronological order."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# The normalization behind stored dedupe keys; see fold() before changing it.
_norm_turkish = fold


def make_dedupe_key(company: str, title: str, location: str) -> str:
    """Normalized company|title|location identity used to merge cross-source duplicates."""
    return "|".join(fold(part) for part in (company, title, location))


def parse_listing_filters(params) -> dict:
    """Map request params (query string or form) to list_listings() kwargs.

    Accepts Starlette QueryParams or FormData. `source` may be repeated; the
    others are single values.
    `starred` is tri-state: absent -> None (no filter), "true" -> True, "false" -> False.
    """

    def text(key: str) -> str:
        value = params.get(key)
        return value.strip() if isinstance(value, str) else ""

    def tri(key: str) -> bool | None:
        value = params.get(key)
        if value is None:
            return None
        return str(value).strip().lower() in ("1", "true", "on", "yes")

    status = text("status")
    return {
        "q": text("q"),
        "source": [source for source in params.getlist("source") if source],
        "city": text("city"),
        "status": status or None,
        "new_only": bool(tri("new_only")),
        "starred": tri("starred"),
        "show_irrelevant": bool(tri("show_irrelevant")),
        "sort": text("sort") or "first_seen",
        "order": text("order") or "desc",
    }


def _has_words(row: sqlite3.Row, words: list[str]) -> bool:
    text = fold(" ".join((row["title"], row["company"], row["location"], row["description"])))
    return all(word in text for word in words)


def _in_city(location: str, city: str) -> bool:
    """`city` is folded. A location that doesn't name every city is kept.

    Baykar gives no city at all, and "İstanbul (Tümü) +4 il daha" hides some.
    """
    folded = fold(location)
    return city in folded or folded in _NO_CITY or "il daha" in folded


def row_to_listing(row: sqlite3.Row) -> dict:
    listing = dict(row)
    for field_name in _JSON_FIELDS:
        listing[field_name] = json.loads(listing.get(field_name) or "[]")
    listing["starred"] = bool(listing["starred"])
    return listing


def _assignments(values: dict) -> tuple[str, list]:
    """("a = ?, b = ?", [1, 2]) for an UPDATE, leaving out columns that are None."""
    given = {column: value for column, value in values.items() if value is not None}
    return ", ".join(f"{column} = ?" for column in given), list(given.values())


def _attach_run_details(conn: sqlite3.Connection, runs: list[sqlite3.Row]) -> list[dict]:
    """Runs as dicts with their `sources` and `logs` rows, two queries in total."""
    items = {run["id"]: {**dict(run), "sources": [], "logs": []} for run in runs}
    marks = ", ".join("?" * len(items))
    for key, table in (("sources", "scrape_sources"), ("logs", "scrape_logs")):
        for row in conn.execute(
            f"SELECT * FROM {table} WHERE run_id IN ({marks}) ORDER BY id", list(items)
        ):
            items[row["run_id"]][key].append(dict(row))
    return list(items.values())


def insert_listing_row(conn: sqlite3.Connection, data: dict) -> int:
    """Insert one listing; timestamps and dedupe_key default to now/computed."""
    now = utcnow()
    row = {
        "kind": data.get("kind", "listing"),
        "title": data["title"],
        "company": data.get("company", ""),
        "location": data.get("location", ""),
        "sources": json.dumps(data.get("sources", []), ensure_ascii=False),
        "source_urls": json.dumps(data.get("source_urls", []), ensure_ascii=False),
        "url": data.get("url", ""),
        "apply_url": data.get("apply_url", ""),
        "posted_date": data.get("posted_date"),
        "deadline": data.get("deadline"),
        "employment_type": data.get("employment_type", ""),
        "description": data.get("description", ""),
        "contact_email": data.get("contact_email", ""),
        "contact_phone": data.get("contact_phone", ""),
        "company_url": data.get("company_url", ""),
        "dedupe_key": data.get("dedupe_key")
        or make_dedupe_key(
            data.get("company", ""), data["title"], data.get("location", "")
        ),
        "first_seen": data.get("first_seen", now),
        "last_seen": data.get("last_seen", now),
        "status": data.get("status", "new"),
        "notes": data.get("notes", ""),
        "starred": 1 if data.get("starred") else 0,
    }
    columns = ", ".join(row)
    placeholders = ", ".join(f":{name}" for name in row)
    cursor = conn.execute(f"INSERT INTO listings ({columns}) VALUES ({placeholders})", row)
    return int(cursor.lastrowid)


class Database:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """A new connection owned by the calling thread; commits on exit.

        Safe to call from any thread. Never pass the yielded connection to
        another thread or cache it on a shared object.
        """
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            # First, so the statements below also wait for locks held elsewhere.
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init(self) -> bool:
        """Create tables if needed. Returns True when the file was newly created."""
        existed = self.db_path.exists()
        with self.connection() as conn:
            conn.executescript(SCHEMA)
            run_repairs(conn)
        return not existed

    def upsert_pagewatcher_state(self, url: str, last_hash: str, last_text: str) -> None:
        """Store or update the last hash+text for a watched URL.

        On the first run this stores the baseline without creating a
        ``page_change`` listing.  Subsequent runs with a different hash
        will cause the scrape engine to create a ``page_change`` entry.
        """
        now = utcnow()
        with self.connection() as conn:
            conn.execute(
                """INSERT INTO pagewatchers (url, last_hash, last_text, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(url) DO UPDATE
                     SET last_hash = excluded.last_hash,
                         last_text = excluded.last_text,
                         updated_at = excluded.updated_at""",
                (url, last_hash, last_text, now),
            )

    def get_pagewatcher_state(self, url: str) -> tuple[str, str] | None:
        """Return (last_hash, last_text) for a watched URL, or None if unseen."""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT last_hash, last_text FROM pagewatchers WHERE url = ?",
                (url,),
            ).fetchone()
        if row is None:
            return None
        return (row["last_hash"], row["last_text"])

    def get_source_state(self, source: str, key: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT value FROM source_state WHERE source = ? AND key = ?",
                (source, key),
            ).fetchone()
        return row["value"] if row else None

    def set_source_state(self, source: str, key: str, value: str) -> None:
        with self.connection() as conn:
            conn.execute(
                """INSERT INTO source_state (source, key, value, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(source, key) DO UPDATE
                     SET value = excluded.value, updated_at = excluded.updated_at""",
                (source, key, value, utcnow()),
            )

    def has_description_for_url(self, url: str, *, open_on: str | None = None) -> bool:
        """True when a stored listing with this URL (or source URL) already has a description.

        With `open_on` (an ISO date), only if its deadline is not before that day.
        """
        if not url:
            return False
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM listings WHERE description <> '' "
                "AND (url = ? OR source_urls LIKE ?) "
                "AND (? IS NULL OR deadline IS NULL OR deadline = '' OR deadline >= ?) LIMIT 1",
                (url, f'%"{url}"%', open_on, open_on),
            ).fetchone()
        return row is not None

    # ---------------------------------------------------------------- listings

    def insert_listing(self, data: dict) -> int:
        with self.connection() as conn:
            return insert_listing_row(conn, data)

    def get_listing(self, listing_id: int) -> dict | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM listings WHERE id = ?", (listing_id,)
            ).fetchone()
        return row_to_listing(row) if row else None

    def get_listing_by_url(self, url: str) -> dict | None:
        if not url:
            return None
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM listings WHERE url = ? LIMIT 1", (url,)).fetchone()
        return row_to_listing(row) if row else None

    def get_listing_by_dedupe(self, company: str, title: str, location: str) -> dict | None:
        key = make_dedupe_key(company, title, location)
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM listings WHERE dedupe_key = ? LIMIT 1", (key,)
            ).fetchone()
        return row_to_listing(row) if row else None

    def list_listings(
        self,
        *,
        q: str | None = None,
        source: Sequence[str] = (),
        city: str | None = None,
        status: str | None = None,
        new_only: bool = False,
        since: str | None = None,
        starred: bool | None = None,
        kind: str | None = None,
        sort: str = "first_seen",
        order: str = "desc",
    ) -> list[dict]:
        """Listings matching every given filter.

        `q` (each word, anywhere) and `city` compare folded text, which SQLite
        cannot do: its LIKE and ORDER BY only understand ASCII letters.
        """
        clauses: list[str] = []
        params: list = []
        if source:
            # Any of the given ids. sources holds a JSON array text like
            # ["youthall","linkedin"].
            clauses.append(f"({' OR '.join(['sources LIKE ?'] * len(source))})")
            params.extend(f'%"{source_id}"%' for source_id in source)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if new_only:
            clauses.append("status = 'new'")
        if since:
            clauses.append("first_seen >= ?")
            params.append(since)
        if starred is True:
            clauses.append("starred = 1")
        elif starred is False:
            clauses.append("starred = 0")
        if kind:
            clauses.append("kind = ?")
            params.append(kind)

        sort_col = sort if sort in SORTABLE_COLUMNS else "first_seen"
        sort_dir = "ASC" if order.lower() == "asc" else "DESC"
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM listings {where} "
            f"ORDER BY {sort_col} {sort_dir}, id DESC"
        )
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        if words := fold(q).split():
            rows = [row for row in rows if _has_words(row, words)]
        if wanted_city := fold(city):
            rows = [row for row in rows if _in_city(row["location"], wanted_city)]
        if sort_col in ("title", "company"):
            rows.sort(key=lambda row: fold(row[sort_col]), reverse=sort_dir == "DESC")
        return [row_to_listing(row) for row in rows]

    def count_listings(self) -> int:
        with self.connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM listings").fetchone()
        return int(row["n"])

    def update_listing(
        self,
        listing_id: int,
        *,
        status: str | None = None,
        notes: str | None = None,
        starred: bool | None = None,
        last_seen: str | None = None,
    ) -> dict | None:
        """Update mutable fields; returns the updated listing or None if missing."""
        if status is not None and status not in STATUSES:
            raise ValueError(f"invalid status: {status!r}")
        sets, params = _assignments(
            {
                "status": status,
                "notes": notes,
                "starred": None if starred is None else int(starred),
                "last_seen": last_seen,
            }
        )
        if not sets:
            return self.get_listing(listing_id)
        with self.connection() as conn:
            cursor = conn.execute(
                f"UPDATE listings SET {sets} WHERE id = ?", [*params, listing_id]
            )
            if cursor.rowcount == 0:
                return None
        return self.get_listing(listing_id)

    # ---------------------------------------------------------- scrape status

    def insert_scrape_run(
        self, triggered_by: str, status: str, started_at: str, finished_at: str | None = None
    ) -> int:
        with self.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO scrape_runs (triggered_by, status, started_at, finished_at) "
                "VALUES (?, ?, ?, ?)",
                (triggered_by, status, started_at, finished_at),
            )
            return int(cursor.lastrowid)

    def insert_scrape_source(
        self,
        run_id: int,
        source: str,
        status: str,
        *,
        listings_found: int = 0,
        error: str = "",
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> int:
        with self.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO scrape_sources "
                "(run_id, source, status, listings_found, error, started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run_id, source, status, listings_found, error, started_at, finished_at),
            )
            return int(cursor.lastrowid)

    def insert_scrape_log(
        self, run_id: int, message: str, *, source: str | None = None,
        level: str = "info", created_at: str | None = None,
    ) -> int:
        with self.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO scrape_logs (run_id, source, level, message, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, source, level, message, created_at or utcnow()),
            )
            return int(cursor.lastrowid)

    def list_scrape_runs(self, limit: int = 20) -> list[dict]:
        """Newest-first run history with per-source rows and logs attached."""
        with self.connection() as conn:
            runs = conn.execute(
                "SELECT * FROM scrape_runs ORDER BY started_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return _attach_run_details(conn, runs)

    def get_scrape_run(self, run_id: int) -> dict | None:
        with self.connection() as conn:
            run = conn.execute(
                "SELECT * FROM scrape_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if run is None:
                return None
            return _attach_run_details(conn, [run])[0]

    def get_running_run(self) -> dict | None:
        """Newest run still marked 'running' (single-scrape guard for the UI)."""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_runs WHERE status = 'running' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def update_scrape_run(
        self, run_id: int, *, status: str | None = None, finished_at: str | None = None
    ) -> bool:
        """Update run status/finish time; returns False when the run is missing."""
        sets, params = _assignments({"status": status, "finished_at": finished_at})
        with self.connection() as conn:
            if not sets:
                query = "SELECT 1 FROM scrape_runs WHERE id = ?"
                return conn.execute(query, (run_id,)).fetchone() is not None
            cursor = conn.execute(
                f"UPDATE scrape_runs SET {sets} WHERE id = ?", [*params, run_id]
            )
            return cursor.rowcount > 0

    def update_scrape_source(
        self,
        run_id: int,
        source: str,
        *,
        status: str | None = None,
        listings_found: int | None = None,
        error: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> bool:
        """Update the per-source row created at 'running' time (live progress)."""
        sets, params = _assignments(
            {
                "status": status,
                "listings_found": listings_found,
                "error": error,
                "started_at": started_at,
                "finished_at": finished_at,
            }
        )
        if not sets:
            return False
        with self.connection() as conn:
            cursor = conn.execute(
                f"UPDATE scrape_sources SET {sets} WHERE run_id = ? AND source = ?",
                [*params, run_id, source],
            )
            return cursor.rowcount > 0

    def delete_scrape_run(self, run_id: int) -> bool:
        """Delete one run; its logs and source rows cascade. Never deletes a running one."""
        with self.connection() as conn:
            cursor = conn.execute(
                "DELETE FROM scrape_runs WHERE id = ? AND status <> 'running'", (run_id,)
            )
            return cursor.rowcount > 0

    def delete_scrape_runs(self, keep_latest: int = 0) -> int:
        """Delete scrape history, keeping the latest N completed runs.

        Never deletes actively running runs, or the one run that says when the
        last full scrape was: without it the app would not catch up at startup.
        Returns the number of runs deleted.
        """
        with self.connection() as conn:
            last_full = self._last_completed_run(conn, 2) or self._last_completed_run(conn, 1)
            cursor = conn.execute(
                "DELETE FROM scrape_runs WHERE id IN ("
                "SELECT id FROM scrape_runs WHERE status <> 'running' "
                "ORDER BY id DESC LIMIT -1 OFFSET ?) AND id <> ?",
                (max(keep_latest, 0), last_full["id"] if last_full else 0),
            )
            return cursor.rowcount

    def last_successful_scrape(self) -> str | None:
        """finished_at of the newest run where every source worked (UI display)."""
        with self.connection() as conn:
            row = self._last_completed_run(conn, 0, ("success",))
        return row["finished_at"] if row else None

    def last_completed_scrape(self, min_sources: int = 0) -> str | None:
        """finished_at of the newest run where at least one source worked (drives catch-up).

        `min_sources` leaves out runs of fewer sources, like `scrape --source hirex`.
        """
        with self.connection() as conn:
            row = self._last_completed_run(conn, min_sources)
        return row["finished_at"] if row else None

    @staticmethod
    def _last_completed_run(
        conn: sqlite3.Connection,
        min_sources: int,
        statuses: tuple[str, ...] = ("success", "partial"),
    ) -> sqlite3.Row | None:
        marks = ", ".join("?" * len(statuses))
        return conn.execute(
            "SELECT id, finished_at FROM scrape_runs "
            f"WHERE status IN ({marks}) AND finished_at IS NOT NULL "
            "AND (SELECT COUNT(*) FROM scrape_sources "
            "     WHERE run_id = scrape_runs.id AND status <> 'skipped') >= ? "
            "ORDER BY finished_at DESC LIMIT 1",
            (*statuses, min_sources),
        ).fetchone()
