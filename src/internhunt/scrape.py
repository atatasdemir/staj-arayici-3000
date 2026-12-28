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
  `expired`, never deleted; only untouched (`new`, not starred) listings expire,
  and a listing seen again is revived from expired to new.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from internhunt.config import Config, is_frozen, load_config, runtime_dir
from internhunt.db import Database, insert_listing_row, make_dedupe_key, utcnow
from internhunt.sources import SOURCE_LABELS, get_adapter_class
from internhunt.sources.base import HttpClient, Listing

# The only auto-expirable state. Every other one is a choice the user made, and an
# expired listing that is seen again comes back as "new", which would undo it.
EXPIRABLE_STATUS = "new"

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

    A page change is news every time: it gets a new `first_seen`, and comes back
    as `new` even if the previous change of that page was dismissed.
    """
    now = utcnow()
    scraped = asdict(item)
    scraped["dedupe_key"] = make_dedupe_key(item.company, item.title, item.location)
    with db.connection() as conn:
        # Take the write lock first, so no other process can store or edit the
        # same listing between the lookup and the write.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM listings "
            "WHERE dedupe_key = ? OR (url <> '' AND url = ?) LIMIT 1",
            (scraped["dedupe_key"], item.url),
        ).fetchone()
        if row is None:
            new = {"sources": [source], "source_urls": [item.url] if item.url else []}
            return insert_listing_row(conn, {**scraped, **new, "first_seen": now, "last_seen": now})

        sources = json.loads(row["sources"] or "[]")
        source_urls = json.loads(row["source_urls"] or "[]")
        if source not in sources:
            sources.append(source)
        if item.url and item.url not in source_urls:
            source_urls.append(item.url)
        del scraped["kind"]  # set once, when the listing is first stored
        fields = {
            **{column: value or row[column] for column, value in scraped.items()},
            "sources": json.dumps(sources, ensure_ascii=False),
            "source_urls": json.dumps(source_urls, ensure_ascii=False),
            "last_seen": now,
            "status": "new" if row["status"] == "expired" else row["status"],
        }
        if row["kind"] == "page_change":
            fields["first_seen"] = now
            if row["status"] in ("ignored", "rejected"):
                fields["status"] = "new"
        try:
            _update_listing_row(conn, row["id"], fields)
        except sqlite3.IntegrityError:
            # Another row already owns this url or dedupe key: keep the old
            # identity fields and refresh everything else.
            del fields["url"], fields["dedupe_key"]
            _update_listing_row(conn, row["id"], fields)
    return int(row["id"])


def _update_listing_row(conn: sqlite3.Connection, listing_id: int, fields: dict) -> None:
    sets = ", ".join(f"{column} = ?" for column in fields)
    conn.execute(f"UPDATE listings SET {sets} WHERE id = ?", [*fields.values(), listing_id])


def expire_missing(
    db: Database,
    seen_ids: set[int],
    successful_sources: set[str],
    run_started: str,
    unseen_cutoffs: dict[str, str] | None = None,
) -> int:
    """Mark vanished listings expired (never delete).

    Only listings whose every source succeeded in this run can be judged
    missing: if one of their sources failed or was skipped, we simply do not
    know whether they are still there. A source that never reads its full list
    (LinkedIn) is judged by time instead: `unseen_cutoffs` maps it to a
    timestamp, and listings last seen before that count as missing there, unless
    their deadline is still ahead. "manual" (a pasted link) is never scraped, so
    it only counts while no scraped source has found the listing.
    """
    cutoffs = unseen_cutoffs or {}
    if not successful_sources and not cutoffs:
        return 0

    today = datetime.now(timezone.utc).date().isoformat()

    def missing_from(source: str, row: sqlite3.Row) -> bool:
        if source in successful_sources:
            return True
        still_open = (row["deadline"] or "") >= today
        return row["last_seen"] < cutoffs.get(source, "") and not still_open

    with db.connection() as conn:
        # Lock first: a status the user sets meanwhile must not be overwritten.
        conn.execute("BEGIN IMMEDIATE")
        candidates = conn.execute(
            "SELECT id, sources, last_seen, deadline FROM listings "
            "WHERE kind = 'listing' AND last_seen < ? AND status = ? AND starred = 0",
            (run_started, EXPIRABLE_STATUS),
        ).fetchall()
        missing = [
            (row["id"],)
            for row in candidates
            if row["id"] not in seen_ids
            and (listing_sources := set(json.loads(row["sources"] or "[]")) - {"manual"})
            and all(missing_from(source, row) for source in listing_sources)
        ]
        conn.executemany("UPDATE listings SET status = 'expired' WHERE id = ?", missing)
    return len(missing)


# ----------------------------------------------------------------- engine run


@dataclass(slots=True)
class _SourceOutcome:
    """What one source produced, handed back to the main thread to be stored."""

    source_id: str
    listings: list[Listing] = field(default_factory=list)
    error: str = ""
    skip_expiry: bool = False
    problems: tuple[str, ...] = ()
    after_store: Callable[[], None] | None = None


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


def _adapter_options(source_id: str, adapter_cls: type, cfg: Config, db: Database) -> dict:
    """Extra constructor arguments a source needs besides `http` and `log`.

    Options the class does not take are left out, so a minimal adapter (or a
    test double) works for any source id.
    """
    options: dict = {
        "youthside": {"slugs": cfg.youthside_slugs},
        "pagewatcher": {"watchers": cfg.watchers, "db": db},
        "linkedin": {"settings": cfg.linkedin, "db": db, "rules": cfg.relevance},
        "youthall": {"rules": cfg.relevance},
        "kariyernet": {"settings": cfg.kariyernet, "db": db},
        "eleman": {"db": db},
        "kockariyerim": {"companies": cfg.kockariyerim_companies},
        "hirex": {"orgs": cfg.hirex_orgs},
        "hrpeak": {"sites": cfg.hrpeak_sites},
        "baykar": {"db": db},
    }.get(source_id, {})
    accepted = inspect.signature(adapter_cls).parameters
    return {name: value for name, value in options.items() if name in accepted}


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
        http = HttpClient(cfg.delay_min, cfg.delay_max)
        adapter = adapter_cls(
            http,
            log=lambda message, level="info": db.insert_scrape_log(
                run_id, message, source=source_id, level=level
            ),
            **_adapter_options(source_id, adapter_cls, cfg, db),
        )
        listings = adapter.search(cfg.keywords, cfg.cities)
        return _SourceOutcome(
            source_id,
            listings,
            skip_expiry=getattr(adapter, "skip_expiry", False),
            problems=tuple(getattr(adapter, "problems", ())),
            after_store=getattr(adapter, "after_store", None),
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
    Raises ScrapeConflict when another run is still going: two at once would
    ask LinkedIn and Kariyer.net twice.
    """
    db = Database(cfg.db_path)
    db.init()
    targets = _select_targets(cfg, sources)
    run_id, started_at = _open_run(db, run_id, triggered_by)
    return _ScrapeRun(cfg, db, run_id, started_at, targets).execute(triggered_by)


def _select_targets(cfg: Config, sources: list[str] | None) -> list[str]:
    """Source ids to run, in config order (or as given on the command line)."""
    if not sources:
        return [sid for sid, enabled in cfg.sources.items() if enabled]
    unknown = [sid for sid in sources if sid not in SOURCE_LABELS]
    if unknown:
        raise ValueError("unknown source(s): " + ", ".join(unknown))
    return list(dict.fromkeys(sources))


def _open_run(db: Database, run_id: int | None, triggered_by: str) -> tuple[int, str]:
    """(id, started_at) of a new run row, or of the given one if it is still running."""
    if run_id is None:
        fail_stale_runs(db)
        running = db.get_running_run()
        if running is not None:
            raise ScrapeConflict(int(running["id"]))
        started_at = utcnow()
        return db.insert_scrape_run(triggered_by, "running", started_at), started_at
    existing = db.get_scrape_run(run_id)
    if existing is None:
        raise ValueError(f"run {run_id} not found")
    if existing["status"] != "running":
        raise ValueError(f"run {run_id} is not running (status={existing['status']})")
    return run_id, existing["started_at"]


class _ScrapeRun:
    """One run: fetches every target and stores the results.

    Only `_fetch` runs in worker threads. Everything that touches this object's
    state (`_record`, `_reapply_shared`, expiry) runs on the main thread.
    """

    def __init__(
        self, cfg: Config, db: Database, run_id: int, started_at: str, targets: list[str]
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.run_id = run_id
        self.started_at = started_at
        self.targets = targets
        self.successful: set[str] = set()
        self.failed: set[str] = set()
        self.skip_expiry: set[str] = set()
        self.seen_ids: set[int] = set()
        # listing id -> source -> items
        self.found_by: dict[int, dict[str, list[Listing]]] = {}

    def execute(self, triggered_by: str) -> dict:
        """Run all targets; returns the finished run row."""
        names = ",".join(self.targets) or "none"
        self._print(f"start: targets={names}")
        self._log(_WORKER_PID_LOG.format(pid=os.getpid()))
        self._log(f"run started (triggered_by={triggered_by}, targets={names})")

        # Adapter modules are imported here, before any worker thread exists.
        adapters = {sid: get_adapter_class(sid) for sid in self.targets}
        if len(self.targets) > 1 and self.cfg.max_workers > 1:
            self._run_parallel(adapters)
        else:
            self._run_sequential(adapters)

        if not self.targets:
            self._log("no enabled sources (config: sources)", "error")
            self._print("no enabled sources")
        elif not any(adapters.values()):
            self._log("no source had an adapter; nothing ran", "error")
        return self._finish()

    # ---------------------------------------------------------------- running

    def _run_sequential(self, adapters: dict[str, type | None]) -> None:
        for source_id, adapter_cls in adapters.items():
            if adapter_cls is None:
                self._record_skipped(source_id)
                continue
            self.db.insert_scrape_source(self.run_id, source_id, "pending")
            self._record(self._fetch(source_id, adapter_cls))

    def _run_parallel(self, adapters: dict[str, type | None]) -> None:
        for source_id, adapter_cls in adapters.items():
            if adapter_cls is None:
                self._record_skipped(source_id)
            else:
                self.db.insert_scrape_source(self.run_id, source_id, "pending")

        pool = ThreadPoolExecutor(
            max_workers=min(self.cfg.max_workers, len(self.targets)),
            thread_name_prefix="scrape",
        )
        try:
            futures = {
                pool.submit(self._fetch, source_id, adapter_cls): source_id
                for source_id, adapter_cls in adapters.items()
                if adapter_cls is not None
            }
            for future in as_completed(futures):
                try:
                    outcome = future.result()
                except Exception as exc:  # e.g. the 'running' write or close() failed
                    outcome = _SourceOutcome(futures[future], error=_describe(exc))
                self._record(outcome)
        finally:
            # If we are leaving early (Ctrl+C, a DB error), don't start queued sources.
            pool.shutdown(cancel_futures=True)
        self._reapply_shared()

    def _fetch(self, source_id: str, adapter_cls: type) -> _SourceOutcome:
        self.db.update_scrape_source(
            self.run_id, source_id, status="running", started_at=utcnow()
        )
        self._print(f"{source_id}: running...")
        return _fetch_source(source_id, adapter_cls, self.cfg, self.db, self.run_id)

    # ---------------------------------------------------------------- storing

    def _record_skipped(self, source_id: str) -> None:
        now = utcnow()
        self.db.insert_scrape_source(
            self.run_id, source_id, "skipped", started_at=now, finished_at=now
        )
        self._log(f"{source_id}: no adapter yet (later milestone)", source=source_id)
        self._print(f"{source_id}: skipped (no adapter)")

    def _record(self, outcome: _SourceOutcome) -> None:
        """Store one finished source's listings and status."""
        source_id, error = outcome.source_id, outcome.error
        if not error:
            try:
                for item in outcome.listings:
                    listing_id = upsert_listing(self.db, item, source_id)
                    self.seen_ids.add(listing_id)
                    by_source = self.found_by.setdefault(listing_id, {})
                    by_source.setdefault(source_id, []).append(item)
                if outcome.after_store is not None:
                    outcome.after_store()
            except Exception as exc:
                error = _describe(exc)
        if error:
            self.failed.add(source_id)
            self.db.update_scrape_source(
                self.run_id, source_id, status="failed", error=error, finished_at=utcnow()
            )
            self._log(f"{source_id}: FAILED - {error}", "error", source_id)
            self._print(f"{source_id}: FAILED - {error}")
            return
        count = len(outcome.listings)
        self.successful.add(source_id)
        if outcome.skip_expiry:
            self.skip_expiry.add(source_id)
        self.db.update_scrape_source(
            self.run_id,
            source_id,
            status="success",
            listings_found=count,
            error="; ".join(outcome.problems),
            finished_at=utcnow(),
        )
        self._log(f"{source_id}: {count} listing(s) stored", source=source_id)
        self._print(f"{source_id}: {count} listing(s)")

    def _reapply_shared(self) -> None:
        """Make merged listings independent of which source finished last.

        Sources were stored in the order they finished, and an upsert is
        last-writer-wins. Where several found the same listing, re-apply them
        in config order so its link and description don't depend on timing.
        """
        for by_source in self.found_by.values():
            if len(by_source) > 1:
                for source_id in self.targets:
                    for item in by_source.get(source_id, ()):
                        self.seen_ids.add(upsert_listing(self.db, item, source_id))

    def _finish(self) -> dict:
        expired = expire_missing(
            self.db,
            self.seen_ids,
            self.successful - self.skip_expiry,
            self.started_at,
            self._unseen_cutoffs(),
        )
        if expired:
            self._log(f"{expired} listing(s) no longer found -> marked expired")
        if not self.successful:
            status = "failed"
        else:
            status = "partial" if self.failed else "success"
        self.db.update_scrape_run(self.run_id, status=status, finished_at=utcnow())
        self._log(
            f"run finished: {status} ({len(self.successful)} ok, "
            f"{len(self.failed)} failed, {expired} expired)"
        )
        self._print(f"finish: {status}")
        return self.db.get_scrape_run(self.run_id)  # type: ignore[return-value]

    def _unseen_cutoffs(self) -> dict[str, str]:
        """These sources only see a slice of their postings per run, so age decides.

        Not for one that found nothing: it may have sat out a cooldown, and weeks of
        being refused must not expire everything it ever found.
        """
        limits = {
            "linkedin": self.cfg.linkedin.expire_unseen_days,
            "kariyernet": self.cfg.kariyernet.expire_unseen_days,
        }
        found = {source for by_source in self.found_by.values() for source in by_source}
        now = datetime.now(timezone.utc)
        return {
            source: (now - timedelta(days=days)).isoformat(timespec="seconds")
            for source, days in limits.items()
            if days and source in self.successful and source in found
        }

    # -------------------------------------------------------------- reporting

    def _log(self, message: str, level: str = "info", source: str | None = None) -> None:
        self.db.insert_scrape_log(self.run_id, message, source=source, level=level)

    def _print(self, message: str) -> None:
        print(f"[run #{self.run_id}] {message}")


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

    try:
        # The subprocess reads the file again. If it was edited badly since this
        # server started, say so here: the subprocess has nowhere to print to.
        load_config()
    except (ValueError, FileNotFoundError) as exc:
        raise SpawnFailure(str(exc)) from exc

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
