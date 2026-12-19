"""Scrape engine: the single entry point that runs adapters and records status.

`python -m internhunt scrape` calls `run_scrape()`; the web server never runs
scraping itself - it launches that CLI as a **separate subprocess**
(`spawn_scrape_process`) and both sides share progress through SQLite.

Sources are fetched in parallel (one worker thread each, up to
`cfg.max_workers`); their listings and statuses are stored by the main thread
as each one finishes.

Guarantees (see AGENTS.md):

- per-source isolation: one adapter's failure is recorded, never fatal;
- upserts preserve `first_seen` and user fields (status/notes/starred);
- listings that disappear from a *fully successful* source are marked
  `expired`, never deleted; workflow states (applied/interview/rejected) are
  protected, and a listing seen again is revived from expired to new.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from internhunt.config import Config, is_frozen, runtime_dir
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


@dataclass(slots=True)
class _SourceOutcome:
    """What one source produced, handed back to the main thread to be stored."""

    source_id: str
    listings: list[Listing] = field(default_factory=list)
    error: str = ""
    skip_expiry: bool = False


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


def _accepts(adapter_cls: type, *names: str) -> bool:
    """Whether the adapter's constructor takes these keyword arguments (test doubles may not)."""
    try:
        params = inspect.signature(adapter_cls.__init__).parameters
    except (TypeError, ValueError):
        return False
    return all(name in params for name in names)


def _fetch_source(
    source_id: str, adapter_cls: type, cfg: Config, db: Database, run_id: int
) -> _SourceOutcome:
    """Run one adapter, with its own HTTP client. Safe to call from a worker thread.

    Writes only log lines (and, for the page watcher, its baselines): listings
    and the source's final status are the caller's job. An adapter failure is
    returned, not raised.
    """
    http = adapter = None
    try:
        extra_kwargs: dict = {}
        if source_id == "youthside":
            extra_kwargs["slugs"] = cfg.youthside_slugs
        elif source_id == "pagewatcher":
            extra_kwargs["watchers"] = cfg.watchers
            extra_kwargs["db"] = db
        elif source_id == "linkedin" and _accepts(adapter_cls, "db", "settings"):
            extra_kwargs["db"] = db
            extra_kwargs["settings"] = cfg.linkedin
        elif source_id == "kockariyerim" and _accepts(adapter_cls, "companies"):
            extra_kwargs["companies"] = cfg.kockariyerim_companies
        elif source_id == "hirex" and _accepts(adapter_cls, "orgs"):
            extra_kwargs["orgs"] = cfg.hirex_orgs
        elif source_id == "hrpeak" and _accepts(adapter_cls, "sites"):
            extra_kwargs["sites"] = cfg.hrpeak_sites
        elif source_id == "baykar" and _accepts(adapter_cls, "db"):
            extra_kwargs["db"] = db
        http = HttpClient(cfg.delay_min, cfg.delay_max)
        adapter = adapter_cls(
            http,
            log=lambda message, level="info": db.insert_scrape_log(
                run_id, message, source=source_id, level=level
            ),
            **extra_kwargs,
        )
        listings = adapter.search(cfg.keywords, cfg.cities)
        return _SourceOutcome(
            source_id, listings, skip_expiry=getattr(adapter, "skip_expiry", False)
        )
    except Exception as exc:  # isolation: one bad source never kills the run
        return _SourceOutcome(source_id, error=_describe(exc))
    finally:
        closable = adapter or http
        if closable is not None:
            closable.close()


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
    skip_expiry: set[str] = set()
    seen_ids: set[int] = set()
    found_by: dict[int, dict[str, list[Listing]]] = {}  # listing id -> source -> items
    attempted = 0

    def record_skipped(source_id: str) -> None:
        now = utcnow()
        db.insert_scrape_source(
            run_id, source_id, "skipped", started_at=now, finished_at=now
        )
        log(f"{source_id}: no adapter yet (later milestone)", "info", source_id)
        print(f"[run #{run_id}] {source_id}: skipped (no adapter)")

    def record(outcome: _SourceOutcome) -> None:
        """Store one finished source's listings and status. Main thread only."""
        source_id, error = outcome.source_id, outcome.error
        if not error:
            try:
                for item in outcome.listings:
                    listing_id = upsert_listing(db, item, source_id)
                    seen_ids.add(listing_id)
                    by_source = found_by.setdefault(listing_id, {})
                    by_source.setdefault(source_id, []).append(item)
            except Exception as exc:
                error = _describe(exc)
        if error:
            db.update_scrape_source(
                run_id, source_id, status="failed", error=error, finished_at=utcnow()
            )
            failed.add(source_id)
            log(f"{source_id}: FAILED - {error}", "error", source_id)
            print(f"[run #{run_id}] {source_id}: FAILED - {error}")
            return
        count = len(outcome.listings)
        db.update_scrape_source(
            run_id, source_id, status="success", listings_found=count, finished_at=utcnow()
        )
        successful.add(source_id)
        if outcome.skip_expiry:
            skip_expiry.add(source_id)
        log(f"{source_id}: {count} listing(s) stored", "info", source_id)
        print(f"[run #{run_id}] {source_id}: {count} listing(s)")

    if len(targets) > 1 and cfg.max_workers > 1:
        # Adapter modules are imported here, before any worker thread exists.
        runnable: dict[str, type] = {}
        for source_id in targets:
            adapter_cls = get_adapter_class(source_id)
            if adapter_cls is None:
                record_skipped(source_id)
            else:
                db.insert_scrape_source(run_id, source_id, "pending")
                runnable[source_id] = adapter_cls
        attempted = len(runnable)

        def work(source_id: str) -> _SourceOutcome:
            db.update_scrape_source(
                run_id, source_id, status="running", started_at=utcnow()
            )
            print(f"[run #{run_id}] {source_id}: running...")
            return _fetch_source(source_id, runnable[source_id], cfg, db, run_id)

        pool = ThreadPoolExecutor(
            max_workers=min(cfg.max_workers, len(targets)), thread_name_prefix="scrape"
        )
        try:
            futures = {pool.submit(work, sid): sid for sid in runnable}
            for future in as_completed(futures):
                try:
                    outcome = future.result()
                except Exception as exc:  # e.g. the 'running' write or close() failed
                    outcome = _SourceOutcome(futures[future], error=_describe(exc))
                record(outcome)
        finally:
            # If we are leaving early (Ctrl+C, a DB error), don't start queued sources.
            pool.shutdown(cancel_futures=True)

        # Sources were stored in the order they finished, and an upsert is
        # last-writer-wins. Where several found the same listing, re-apply them
        # in config order so its link and description don't depend on timing.
        for by_source in found_by.values():
            if len(by_source) > 1:
                for source_id in targets:
                    for item in by_source.get(source_id, ()):
                        seen_ids.add(upsert_listing(db, item, source_id))
    else:
        for source_id in targets:
            adapter_cls = get_adapter_class(source_id)
            if adapter_cls is None:
                record_skipped(source_id)
                continue
            attempted += 1
            db.insert_scrape_source(run_id, source_id, "running", started_at=utcnow())
            print(f"[run #{run_id}] {source_id}: running...")
            record(_fetch_source(source_id, adapter_cls, cfg, db, run_id))

    if not targets:
        log("no enabled sources (config: sources)", "error")
        print(f"[run #{run_id}] no enabled sources")
    elif attempted == 0:
        log("no source had an adapter; nothing ran", "error")

    expired_count = expire_missing(db, seen_ids, successful - skip_expiry, started_at)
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
    """Launch the `scrape` CLI command as a separate OS process.

    Scraping (and any future Playwright use) must never run inside the web
    server process. stdout/stderr go to DEVNULL: progress lives in SQLite.
    """
    env = os.environ.copy()
    if is_frozen():
        # sys.executable is internhunt.exe itself: there is no `-m`. Without the
        # reset, a onefile child runs out of this process's unpacked temp folder,
        # which is deleted when the server exits - even mid-scrape.
        command = [sys.executable, "scrape"]
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    else:
        command = [sys.executable, "-m", "internhunt", "scrape"]
    command += ["--run-id", str(run_id), "--triggered-by", triggered_by]
    kwargs: dict = {
        "cwd": str(runtime_dir()),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": env,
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
