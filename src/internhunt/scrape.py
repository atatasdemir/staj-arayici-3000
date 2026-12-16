"""Scrape engine: the single entry point that runs adapters and records status.

`python -m internhunt scrape` calls `run_scrape()`; the web server never runs
scraping itself - it launches that CLI as a **separate subprocess**
(`spawn_scrape_process`) and both sides share progress through SQLite.

Guarantees (see AGENTS.md):

- per-source isolation: one adapter's failure is recorded, never fatal;
- upserts preserve `first_seen` and user fields (status/notes/starred);
- listings that disappear from a *fully successful* source are marked
  `expired`, never deleted; workflow states (applied/interview/rejected) are
  protected, and a listing seen again is revived from expired to new.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from internhunt.config import Config, project_root
from internhunt.db import Database, make_dedupe_key, utcnow
from internhunt.sources import SOURCE_LABELS, get_adapter_class
from internhunt.sources.base import HttpClient, Listing

# Statuses the user manages by hand; a vanished listing must not overwrite them.
PROTECTED_STATUSES: tuple[str, ...] = ("applied", "interview", "rejected")
# Auto-expirable states (everything except protected + already expired).
EXPIRABLE_STATUSES: tuple[str, ...] = ("new", "saved", "ignored")

# A 'running' row with no recorded PID is considered dead after this long.
STALE_RUN_MINUTES = 30
# Upper bound even when the recorded PID is alive: after a reboot the OS may
# have handed that PID to an unrelated process.
MAX_RUN_MINUTES = 6 * 60

# Written to scrape_logs by the scraper itself and by the web process that spawned it.
_WORKER_PID_LOG = "scrape process started (pid {pid})"
_PID_RE = re.compile(r"^(?:scrape process|web: subprocess) started \(pid (\d+)\)$")


class ScrapeConflict(RuntimeError):
    """Another scrape run is already in progress."""

    def __init__(self, run_id: int) -> None:
        super().__init__(f"scrape already running (run #{run_id})")
        self.run_id = run_id


class NoRunnableSources(RuntimeError):
    """Nothing to run: no enabled source has an adapter."""


class SpawnFailure(RuntimeError):
    """The subprocess could not be started."""


# --------------------------------------------------------------------- upsert


def upsert_listing(db: Database, item: Listing, source: str) -> int:
    """Insert or refresh one scraped listing; returns its id.

    Match order: dedupe key (company|title|location, cross-source merge),
    then exact URL. On update: scraped fields are refreshed (empty incoming
    values never blank out known data), `sources`/`source_urls` merge, and an
    `expired` listing seen again revives to `new`. `first_seen`, `notes`,
    `starred` and workflow statuses are never touched.
    """
    now = utcnow()
    dedupe_key = make_dedupe_key(item.company, item.title, item.location)
    incoming_url = item.url or ""
    with db.connection() as conn:
        row = conn.execute(
            "SELECT * FROM listings "
            "WHERE dedupe_key = ? OR (url <> '' AND url = ?) LIMIT 1",
            (dedupe_key, incoming_url),
        ).fetchone()

    if row is None:
        return db.insert_listing(
            {
                "kind": item.kind,
                "title": item.title,
                "company": item.company,
                "location": item.location,
                "sources": [source],
                "source_urls": [incoming_url] if incoming_url else [],
                "url": incoming_url,
                "apply_url": item.apply_url,
                "posted_date": item.posted_date,
                "deadline": item.deadline,
                "employment_type": item.employment_type,
                "description": item.description,
                "contact_email": item.contact_email,
                "contact_phone": item.contact_phone,
                "company_url": item.company_url,
                "dedupe_key": dedupe_key,
                "first_seen": now,
                "last_seen": now,
            }
        )

    sources = json.loads(row["sources"] or "[]")
    source_urls = json.loads(row["source_urls"] or "[]")
    if source not in sources:
        sources.append(source)
    if incoming_url and incoming_url not in source_urls:
        source_urls.append(incoming_url)

    status = "new" if row["status"] == "expired" else row["status"]
    fields = {
        "title": item.title or row["title"],
        "company": item.company or row["company"],
        "location": item.location or row["location"],
        "url": incoming_url or row["url"],
        "apply_url": item.apply_url or row["apply_url"],
        "posted_date": item.posted_date or row["posted_date"],
        "deadline": item.deadline or row["deadline"],
        "employment_type": item.employment_type or row["employment_type"],
        "description": item.description or row["description"],
        "contact_email": item.contact_email or row["contact_email"],
        "contact_phone": item.contact_phone or row["contact_phone"],
        "company_url": item.company_url or row["company_url"],
        "dedupe_key": dedupe_key,
        "sources": json.dumps(sources, ensure_ascii=False),
        "source_urls": json.dumps(source_urls, ensure_ascii=False),
        "last_seen": now,
        "status": status,
    }
    sets = ", ".join(f"{column} = ?" for column in fields)
    params = list(fields.values()) + [row["id"]]
    with db.connection() as conn:
        try:
            conn.execute(f"UPDATE listings SET {sets} WHERE id = ?", params)
        except sqlite3.IntegrityError:
            # Another row already owns this url or dedupe key: keep the old
            # identity fields and refresh everything else.
            for column in ("url", "dedupe_key"):
                fields.pop(column, None)
            sets = ", ".join(f"{column} = ?" for column in fields)
            conn.execute(
                f"UPDATE listings SET {sets} WHERE id = ?",
                list(fields.values()) + [row["id"]],
            )
    return int(row["id"])


def expire_missing(
    db: Database,
    seen_ids: set[int],
    successful_sources: set[str],
    run_started: str,
) -> int:
    """Mark vanished listings expired (never delete).

    Only listings whose every source succeeded in this run can be judged
    missing: if one of their sources failed or was skipped, we simply do not
    know whether they are still there.
    """
    if not successful_sources:
        return 0
    expired = 0
    for listing in db.list_listings(kind="listing"):
        if listing["id"] in seen_ids:
            continue
        if listing["status"] not in EXPIRABLE_STATUSES:
            continue
        listing_sources = set(listing["sources"])
        if not listing_sources or not listing_sources.issubset(successful_sources):
            continue
        if listing["last_seen"] >= run_started:
            continue
        db.update_listing(listing["id"], status="expired")
        expired += 1
    return expired


# ----------------------------------------------------------------- engine run


def run_scrape(
    cfg: Config,
    *,
    sources: list[str] | None = None,
    triggered_by: str = "manual",
    run_id: int | None = None,
) -> dict:
    """Run the requested adapters once and record everything in SQLite.

    `sources=None` uses the enabled sources from config; an explicit list
    overrides config enablement (CLI `--source`). `run_id` reuses a run row
    the web server already created (so the UI knows the id up front).
    """
    db = Database(cfg.db_path)
    db.init()

    if sources:
        unknown = [sid for sid in sources if sid not in SOURCE_LABELS]
        if unknown:
            raise ValueError("unknown source(s): " + ", ".join(unknown))
        targets = list(dict.fromkeys(sources))
    else:
        targets = [sid for sid, enabled in cfg.sources.items() if enabled]

    if run_id is None:
        started_at = utcnow()
        run_id = db.insert_scrape_run(triggered_by, "running", started_at)
    else:
        existing = db.get_scrape_run(run_id)
        if existing is None:
            raise ValueError(f"run {run_id} not found")
        if existing["status"] != "running":
            raise ValueError(f"run {run_id} is not running (status={existing['status']})")
        started_at = existing["started_at"]

    def log(message: str, level: str = "info", source: str | None = None) -> None:
        db.insert_scrape_log(run_id, message, source=source, level=level)

    print(f"[run #{run_id}] start: targets={','.join(targets) or 'none'}")
    log(_WORKER_PID_LOG.format(pid=os.getpid()))
    log(
        f"run started (triggered_by={triggered_by}, "
        f"targets={','.join(targets) or 'none'})"
    )

    successful: set[str] = set()
    failed: set[str] = set()
    inconclusive: set[str] = set()
    seen_ids: set[int] = set()
    attempted = 0

    for source_id in targets:
        adapter_cls = get_adapter_class(source_id)
        if adapter_cls is None:
            now = utcnow()
            db.insert_scrape_source(
                run_id, source_id, "skipped", started_at=now, finished_at=now
            )
            log(f"{source_id}: no adapter yet (later milestone)", "info", source_id)
            print(f"[run #{run_id}] {source_id}: skipped (no adapter)")
            continue

        attempted += 1
        db.insert_scrape_source(
            run_id, source_id, "running", started_at=utcnow()
        )
        print(f"[run #{run_id}] {source_id}: running...")
        adapter = None
        try:
            # Build adapter kwargs: some adapters need extra config params
            extra_kwargs = {}
            if source_id == "youthside":
                extra_kwargs["slugs"] = cfg.youthside_slugs
            elif source_id == "pagewatcher":
                extra_kwargs["watchers"] = cfg.watchers
                extra_kwargs["db"] = db
            adapter = adapter_cls(
                HttpClient(cfg.delay_min, cfg.delay_max),
                log=lambda message, level="info", sid=source_id: db.insert_scrape_log(
                    run_id, message, source=sid, level=level
                ),
                **extra_kwargs,
            )
            listings = adapter.search(cfg.keywords, cfg.cities)
            if getattr(adapter, "inconclusive", False):
                inconclusive.add(source_id)
            for item in listings:
                seen_ids.add(upsert_listing(db, item, source_id))
        except Exception as exc:  # isolation: one bad source never kills the run
            error_text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            db.update_scrape_source(
                run_id, source_id, status="failed", error=error_text, finished_at=utcnow()
            )
            failed.add(source_id)
            log(f"{source_id}: FAILED - {error_text}", "error", source_id)
            print(f"[run #{run_id}] {source_id}: FAILED - {error_text}")
        else:
            db.update_scrape_source(
                run_id,
                source_id,
                status="success",
                listings_found=len(listings),
                finished_at=utcnow(),
            )
            successful.add(source_id)
            log(f"{source_id}: {len(listings)} listing(s) stored", "info", source_id)
            print(f"[run #{run_id}] {source_id}: {len(listings)} listing(s)")
        finally:
            if adapter is not None:
                adapter.close()

    if not targets:
        log("no enabled sources (config: sources)", "error")
        print(f"[run #{run_id}] no enabled sources")
    elif attempted == 0:
        log("no source had an adapter; nothing ran", "error")

    expired_count = expire_missing(db, seen_ids, successful - inconclusive, started_at)
    if expired_count:
        log(
            f"{expired_count} listing(s) no longer found -> marked expired",
            "info",
        )

    status = (
        "success"
        if successful and not failed
        else "partial"
        if successful
        else "failed"
    )
    db.update_scrape_run(run_id, status=status, finished_at=utcnow())
    log(
        f"run finished: {status} ({len(successful)} ok, {len(failed)} failed, "
        f"{expired_count} expired)",
        "info",
    )
    print(f"[run #{run_id}] finish: {status}")
    return db.get_scrape_run(run_id)  # type: ignore[return-value]


# --------------------------------------------------- subprocess integration


def spawn_scrape_process(run_id: int, triggered_by: str = "manual") -> int:
    """Launch `python -m internhunt scrape` as a separate OS process.

    Scraping (and any future Playwright use) must never run inside the web
    server process. stdout/stderr go to DEVNULL: progress lives in SQLite.
    """
    command = [
        sys.executable,
        "-m",
        "internhunt",
        "scrape",
        "--run-id",
        str(run_id),
        "--triggered-by",
        triggered_by,
    ]
    kwargs: dict = {
        "cwd": str(project_root()),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": os.environ.copy(),
    }
    if os.name == "nt":
        # Do not flash a console window on Windows.
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(command, **kwargs)
    return process.pid


def _pid_alive(pid: int) -> bool:
    """Whether a process with this PID currently exists. Never signals it."""
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) is NOT a probe on Windows (0 is CTRL_C_EVENT).
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        query_limited_information, still_active, access_denied = 0x1000, 259, 5
        handle = kernel32.OpenProcess(query_limited_information, False, pid)
        if not handle:
            return ctypes.get_last_error() == access_denied
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)

    try:
        # If it is our own child and has exited, collect it: a zombie would
        # otherwise look alive for as long as the web server runs.
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass  # not our child
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _stale_reason(db: Database, run: dict, max_age_minutes: int) -> str | None:
    """Why this 'running' row should be reaped, or None if it looks healthy."""
    age = datetime.now(timezone.utc) - datetime.fromisoformat(run["started_at"])
    minutes = int(age.total_seconds() // 60)
    with db.connection() as conn:
        messages = conn.execute(
            "SELECT message FROM scrape_logs "
            "WHERE run_id = ? AND source IS NULL ORDER BY id DESC",
            (run["id"],),
        ).fetchall()
    # Newest first: the scraper's own PID wins over the launcher's.
    pid = next(
        (int(m.group(1)) for row in messages if (m := _PID_RE.match(row["message"]))),
        None,
    )
    if pid is None:
        if minutes >= max_age_minutes:
            return f"no process recorded, still 'running' after {minutes} min"
        return None
    if not _pid_alive(pid):
        return f"process {pid} is no longer alive"
    if minutes >= MAX_RUN_MINUTES:
        return f"still 'running' after {minutes} min"
    return None


def fail_stale_runs(db: Database, max_age_minutes: int = STALE_RUN_MINUTES) -> list[int]:
    """Mark every orphaned 'running' row failed; returns the reaped run ids.

    Cheap enough to call on every status check. A run with a live process is
    left alone however long it takes (up to MAX_RUN_MINUTES).
    """
    with db.connection() as conn:
        running = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM scrape_runs WHERE status = 'running' ORDER BY id"
            ).fetchall()
        ]
    reaped: list[int] = []
    for run in running:
        reason = _stale_reason(db, run, max_age_minutes)
        if reason is None:
            continue
        now = utcnow()
        with db.connection() as conn:
            # Conditional: the scraper may have written its final status
            # between our read and now, and that result must win.
            cursor = conn.execute(
                "UPDATE scrape_runs SET status = 'failed', finished_at = ? "
                "WHERE id = ? AND status = 'running'",
                (now, run["id"]),
            )
            if cursor.rowcount == 0:
                continue
            conn.execute(
                "UPDATE scrape_sources SET status = 'failed', finished_at = ?, "
                "error = 'stale/orphaned run' "
                "WHERE run_id = ? AND status IN ('pending', 'running')",
                (now, run["id"]),
            )
            conn.execute(
                "INSERT INTO scrape_logs (run_id, level, message, created_at) "
                "VALUES (?, 'error', ?, ?)",
                (run["id"], f"marked failed: stale/orphaned run ({reason})", now),
            )
        reaped.append(run["id"])
    return reaped


def start_scrape_via_subprocess(
    db: Database, cfg: Config, *, triggered_by: str = "manual"
) -> int:
    """Create a run row and spawn the CLI. Returns the run id.

    Raises ScrapeConflict / NoRunnableSources / SpawnFailure for the caller
    (API -> HTTP status, UI -> message) to translate.
    """
    fail_stale_runs(db)
    running = db.get_running_run()
    if running is not None:
        raise ScrapeConflict(int(running["id"]))

    runnable = [
        sid for sid, enabled in cfg.sources.items()
        if enabled and get_adapter_class(sid)
    ]
    if not runnable:
        enabled = [sid for sid, on in cfg.sources.items() if on]
        if enabled:
            raise NoRunnableSources(
                "enabled sources have no adapter yet: " + ", ".join(enabled)
            )
        raise NoRunnableSources(
            "no enabled sources (config.yaml: sources; youthall ships disabled "
            "because of its ToS - enable it knowingly)"
        )

    run_id = db.insert_scrape_run(triggered_by, "running", utcnow())
    try:
        pid = spawn_scrape_process(run_id, triggered_by)
    except OSError as exc:
        db.update_scrape_run(run_id, status="failed", finished_at=utcnow())
        db.insert_scrape_log(
            run_id, f"subprocess could not start: {exc}", level="error"
        )
        raise SpawnFailure(str(exc)) from exc
    db.insert_scrape_log(run_id, f"web: subprocess started (pid {pid})")
    print(f"[web] scrape run #{run_id} spawned pid={pid}")
    return run_id
