# AGENTS.md

Personal internship finder for a mechanical engineering student in Turkey.
Keep this file in sync with the codebase. It runs on the user's Windows PC and on their Android phone in Termux; each copy has its own database.

## Commands (PowerShell — all verified)

```powershell
uv sync                                  # install deps into .venv (Python 3.12)
uv run pytest                            # full test suite (the only verification step — no linter/typecheck is configured yet)
uv run pytest tests/test_db.py           # one test file
uv run pytest tests/test_db.py::test_init_creates_schema_with_wal   # one test
.\InternHunt.cmd                         # what the user double-clicks: git pull, then serve --open (scripts/start.ps1)
uv run python -m internhunt serve        # web UI on config host/port (default 127.0.0.1:8000)
uv run python -m internhunt serve --port 8123
uv run python -m internhunt scrape       # run enabled source adapters (the single scrape entry point)
uv run python -m internhunt scrape --source youthall   # one source, overrides config enablement
uv run python -m internhunt seed-demo    # insert demo data into an EMPTY db (development only)
uv build                                 # wheel/sdist — templates/static ship inside the package
.\scripts\register_task.ps1              # daily Task Scheduler job (no admin needed); -RunTime HH:mm, -Unregister to remove
$env:INTERNHUNT_AUTH_PASSWORD="..."; uv run python -m internhunt serve   # whole app behind HTTP Basic Auth (required for any non-loopback host)
```

- Scrape exit codes: `0` success, `1` partial (some source failed), `2` failed/bad usage.
- One-off config overrides: `$env:INTERNHUNT_PORT="9000"; uv run python -m internhunt serve`
- First run creates `data/internhunt.db` (gitignored) **empty** — demo seeding is
  off by default (`seed_demo_data`, or `INTERNHUNT_SEED_DEMO_DATA=1`, or `seed-demo`).

## Hard rules

- **Cross-platform only**: Python 3.12+ with uv; `pathlib` everywhere, no hardcoded paths, no POSIX-only calls, `.gitattributes` enforcing LF. Give all run instructions as **PowerShell** commands; no bash-only scripts.
- **Single scrape entry point**: `python -m internhunt scrape [--source X]`. The web "Scrape now" button launches this CLI as a **separate subprocess** and reads progress from DB status/log rows. **Never run Playwright inside the web server process** (Windows asyncio event-loop issues).
- **Scheduling is external**, not in-process: Windows Task Scheduler via a PowerShell script using `Register-ScheduledTask` (with "run as soon as possible after missed start").
- **Startup catch-up**: if the last scrape that was not a total failure (`last_completed_scrape()`: `success` or `partial`) is older than N hours (default 20, configurable), trigger a scrape automatically on web app start. The user's PC is often not booted into Windows, so scheduled runs get missed. Runs of a single source (`scrape --source X`) do not count when more are enabled, and clearing the history keeps the last full run.
- **Isolation**: a failure in one source must never crash the others. Record per-source errors in the DB and show them in the UI.
- **Never guess DOM**: inspect the real page/network requests before writing selectors; prefer JSON endpoints over HTML parsing. Keep each site's selectors and URL patterns in one place per adapter.
- **Never invent data**: contact info only from actual page text (regex + Turkish phrasing like "başvuru için", "CV'nizi ... adresine gönderin"). Leave empty if not found.
- **Scraping ethics**: personal use only; check robots.txt/terms per site before enabling its adapter; randomized delays, normal browser UA, caching, retries with backoff. LinkedIn = public logged-out pages only — never log in or automate the account. No CAPTCHA/login-wall bypassing anywhere. If blocked: degrade gracefully with a clear message plus an "add listing by URL" fallback (parses one pasted job link), never work around it.
- **No Indeed** adapter.
- **No containers, no server deployment, no .exe, no JSON API**: the user had all of them removed (Dec 2026). Only `/api/health` and the CSV export are left under `/api`.

## Architecture

- One adapter per source in `src/internhunt/sources/`, behind a common interface: `search(keywords, locations) -> list[Listing]`. A new source = a new adapter only.
- Web server and scraper are **separate processes sharing one SQLite file** (WAL mode).
- **Sources scrape in parallel**: with more than one target and `max_workers > 1`, `run_scrape` runs each adapter in a `ThreadPoolExecutor` worker with its own `HttpClient`; otherwise it runs on the main thread, no pool. Workers only fetch (plus log lines and page-watcher baselines). Listing upserts and final source statuses happen on the main thread as each future completes, expiry after the last one. Upserts are last-writer-wins, so listings found by several sources are re-applied in config order at the end — keep merge results independent of completion order. An adapter sets `skip_expiry = True` when its result is partial or inconclusive.
- Frontend: server-rendered Jinja2 + HTMX + Pico.css (vendored in `static/`, no CDN, no build step). Mobile-first, responsive.
- Config precedence: built-in defaults → `config.yaml` → `INTERNHUNT_*` env vars (see `config.py` docstring for the full list; list vars accept JSON or `;`-separated).
- Security: bind `127.0.0.1` by default; optional single-user password (env var `INTERNHUNT_AUTH_PASSWORD` only) enforced as HTTP Basic Auth by one middleware in front of every route, **required whenever the effective bind address (`serve --host` included) is not loopback** — the DB holds personal notes and application statuses. Details and the public-path list: "Password gate gotchas".

## Directory layout

```
.
├── config.yaml              # committed defaults, no secrets
├── InternHunt.cmd           # double-click starter, runs scripts/start.ps1
├── scripts/                 # start.ps1, register_task.ps1
├── pyproject.toml, uv.lock  # uv-managed; deps + pytest config
├── .gitattributes           # forces LF everywhere (.bat/.cmd -> CRLF)
├── data/                    # SQLite DB (gitignored, created on first run)
├── src/internhunt/
│   ├── __main__.py          # CLI: `serve`, `open`, `scrape` (single entry point), `seed-demo`
│   ├── config.py            # defaults -> config.yaml -> env; project_root() resolution
│   ├── db.py                # Database class, schema, filters, dedupe key, run/source status
│   ├── scrape.py            # engine: run_scrape, upsert/expire, subprocess spawn
│   ├── app.py               # create_app() factory + server-rendered UI routes, health check
│   ├── export.py            # CSV export
│   ├── security.py          # BasicAuthMiddleware (password gate), SameOriginMiddleware, bind-address guard
│   ├── import_url.py        # add listing by URL
│   ├── repairs.py           # one-time fixes of stored rows
│   ├── fake.py              # demo listings + demo scrape runs (`seed-demo` only)
│   ├── text.py              # fold()/strip_diacritics(): Turkish-aware text matching, used everywhere
│   ├── relevance.py         # read-time relevance score + hiding of off-topic listings
│   ├── sources/             # base (interface+HttpClient), parsing (shared HTML/JSON-LD/date/city helpers), one module per adapter, registry, NOTES.md (findings per site)
│   ├── sections.py          # groups listings into the sections of the listings page, and folds a company with many listings into one entry
│   ├── templates/           # base, listings, _listing_list, detail, _detail, scrape, _scrape_panel, _source_chips, settings
│   └── static/              # pico.min.css, htmx.min.js (vendored), app.css, icons/
├── tests/                   # conftest + one or more files per module and adapter
│   └── fixtures/            # saved pages and API answers of the scraped sites
```

## Web app and database

- **Demo seed**: `python -m internhunt seed-demo` (or `seed_demo_data`/`INTERNHUNT_SEED_DEMO_DATA`) inserts ~14 fake listings, one `page_change` entry, and two demo scrape runs (`triggered_by='demo'`, one with an HTTP 429 error log) so every view has data — it refuses to run on a non-empty DB. Fresh DBs stay **empty** now that real scrapers exist. Demo contacts use the reserved `example.com` domain.
- **Form parsing needs `python-multipart`** (already a dependency) — `await request.form()` crashes without it; the failure shows up as an `AssertionError` deep in starlette, not an import error.
- **One SQLite connection per operation**: FastAPI runs sync handlers in a worker thread and the scraper writes from per-source worker threads, so never share a `sqlite3.Connection` (on `app.state` or anywhere else); use `Database.connection()` (WAL + `busy_timeout` are set there). That is the whole thread-safety story — no lock needed.
- **Windows console codepages**: non-ASCII in `print()` can crash startup (cp1252 can't encode `→`). `__main__.py` reconfigures stdout/stderr with `errors="replace"`; keep new console output ASCII-safe.
- **CSV export is UTF-8 with BOM** (`utf-8-sig`) so Turkish text survives Excel.
- **HTMX pattern**: mutations POST to UI routes that return fresh partials; `#listing-list` and `#detail-content` re-fetch via the `listingsChanged` body event.
- Template context gets `status_labels`, `source_labels`, and `config` as Jinja globals (registered in `app.py`).

## Refactor notes (Dec 2026)

- **Shared helpers**: text folding lives in `text.py`, HTML/JSON-LD/date/city parsing in `sources/parsing.py`. Use them in new adapters; only selectors and site quirks belong in the adapter. `fold()` builds the stored dedupe keys and pagewatcher's `_norm()` feeds stored hashes: changing either output breaks matching against existing rows.
- **Relevance scores are cached in memory** (`_score`, keyed by title, description and rules), because every page view scores every listing. It must stay a pure function of its arguments.
- **Search and city filters compare `fold()`ed text in Python**, after the SQL: SQLite's `LIKE` and `ORDER BY` only understand ASCII letters ("muhendis" found nothing). The city filter keeps listings that name no city, because Baykar never gives one.
- **`/listings` is `no-store`**: the page and its HTMX fragment share the URL, and Back showed the cached bare fragment.
- **The save and status controls on the detail page send the note box along**, because their response replaces it.
- **`repairs.py` fixes stored rows once per database** (`PRAGMA user_version` counts the steps). Add new steps at the end of `_STEPS`.
- **An empty result must prove itself**: when a page has no cards, an adapter returns `[]` without `skip_expiry` only if the page itself says it is empty. Otherwise raise `SourceError`, or `report_problem()` + `skip_expiry`.
- **One run at a time**: `run_scrape` raises `ScrapeConflict` when another run is live (the CLI then exits 0).
- **config.yaml mistakes**: keys left empty mean "not set", a wrong value raises `ConfigError` naming the setting, unknown keys only warn (`Config.warnings`, shown on Tarama and Ayarlar). A new setting must be added to `_KNOWN_KEYS`. The web app loads the file before it spawns a scrape, because the subprocess has nowhere to print to.
- **HTMX ignores the body of 4xx/5xx responses**: a UI route that has something to say answers HTMX with 200. For everything else `base.html` shows a general notice.
- **UI form routes are plain `def`** and get the form through `FormDep`. An `async def` route that touches SQLite or fetches a URL blocks every other request.
- **`upsert_listing` and `expire_missing` start with `BEGIN IMMEDIATE`**: lookup and write are one transaction, so the web app and the scraper can't overwrite each other's change in between.
- `run_scrape` only validates and opens the run; `_ScrapeRun` does the work. `_fetch` is its only method that runs in worker threads.

## Scrape engine

- **Partly working sources**: when `search()` returns but could not read something (a watched page without text, a city without an id), call `self.report_problem()`: the source stays `success`, and the text shows in the run table's "Hata" column.
- **Subprocess contract**: the web app creates the `scrape_runs` row first (`status='running'`) and spawns `sys.executable -m internhunt scrape --run-id N --triggered-by manual` with `cwd=project_root()`, stdout/stderr → `DEVNULL` (progress lives in SQLite), env inherited, and `CREATE_NO_WINDOW` on Windows. `start_scrape_via_subprocess` creates the row itself - callers (including startup catch-up) must never pre-insert one. Orphaned `running` rows are marked failed by `fail_stale_runs`, called on app startup, on every scrape status check (the panel), before clearing history and before a new start: reaped when the recorded PID is dead, when no PID was recorded and the row is older than 30 min, or unconditionally after 6 h (PID reuse). The scraper logs its own PID (on Windows the venv launcher's PID differs). Never probe a PID with `os.kill(pid, 0)` on Windows. A live run yields **409** with its `run_id`. Tests stub `spawn_scrape_process` globally in `conftest.py` - the real CLI would open the real DB. No runnable source (enabled + has adapter) → **422** without creating a row.
- **Expiry rule**: only listings whose *every* source succeeded this run can be judged missing (a failed/skipped source means we don't know). Only `new` listings expire: every other status is the user's choice, and reviving would reset it to `new`. LinkedIn sets `skip_expiry` on every narrowed run, so its listings expire by age instead (`linkedin.expire_unseen_days`, `unseen_cutoffs` in `expire_missing`); `kind='page_change'` exempt; seen-again `expired` revives to `new` (a re-listed job must not stay stale). Never delete. Age never expires a listing whose deadline is still ahead. `expire_unseen_days` must stay well above `posted_within_days`: an older posting can no longer be seen again although it is open.
- **HTMX polling**: the scrape panel renders `hx-get="/scrape/refresh" hx-trigger="every 3s"` **only while a run is running** — an idle panel has no `hx-get` at all (otherwise HTMX's default trigger would fire it on every click). When the polled response returns an idle panel, polling stops by itself.
- **Adapter registry**: `sources/ADAPTERS` maps id → `"module:Class"` string and is imported lazily (config → sources must stay cycle-free). `run_scrape` skips unknown adapters with a `skipped` row.
- **Politeness**: `HttpClient` sends a desktop browser UA + `Accept-Language: tr-TR`, sleeps `uniform(delay_min, delay_max)` before every attempt, retries 429/5xx/connect errors 3× with exponential backoff + jitter (honors `Retry-After`, capped 60 s), and treats other 4xx as immediate `HttpStatusError` (a `SourceError` with `status_code`). Per request, `get(delay=...)` overrides the pause and `get(no_retry={...})` makes the listed statuses fail without retrying. `sleep`/`rng`/`transport` are injectable — tests use `httpx.MockTransport` with committed fixtures and zero network.

## Relevance filter

- **Relevance is computed at read time, never stored** (`relevance.py`). `query_listings()` wraps `db.list_listings()` for the page and the CSV export: it scores every row, hides `score < relevance.threshold` unless `show_irrelevant=true`, and handles `sort=relevance` in Python (the DB layer never sees either key). Changing the term lists in `config.yaml` re-scores the whole DB on the next request; scrapers keep storing everything.
- Title terms carry the weight; the description only adds a capped +2 when it names makine/mechanical engineering (generic "all departments" programs float up, but a long text can never rescue a marketing title). "Not a summer internship" terms (part time, working student, uzun dönem, long term, 6 months, MYO) subtract 2-3: a zorunlu staj is a full-time summer internship.
- Matching is on Turkish-folded text at word starts (suffixes still match); terms of 3 letters or less (`it`, `hr`, `ai`, `qa`, `rf`, `bd`) are whole-word only, and a space in a term also matches `-`/`_`/`/`. Never add a short term without that guard: "it" is in "with".
- Page changes and statuses saved/applied/interview/rejected are never hidden.
- Don't verify against a copy of a real DB with `create_app()` and a low `catch_up_hours`: the startup catch-up spawns the real CLI, which loads `config.yaml` (not your config object) and can scrape live sites. Use `catch_up_hours` large or the DB directly.

## Add listing by URL

- **Add-by-URL fallback** (no login/CAPTCHA bypass): `src/internhunt/import_url.py` fetches one pasted URL and parses it into a `Listing` without inventing missing fields.
  - LinkedIn public job URLs (`/jobs/view/...`, or a job list link with `currentJobId`) are normalized (tracking query stripped) and parsed with the LinkedIn parser.
  - Job pages of six scraped sites use that adapter's `parse_detail` (`_SITE_PARSERS`); their search pages are refused.
  - Other URLs use JobPosting JSON-LD, whose title is never cut. Without one, the page must contain an internship word.
  - The source is `manual`, not the site's id: the next scrape would otherwise close a listing its own search does not find. `expire_missing` ignores `manual` once a scraped source has found the listing too. Importing a stored listing only fills its gaps.
  - Blocked/authwall/unparseable/invalid URLs raise `ImportURLError` with a clear message.
  - The result is upserted via the normal scrape upsert path (`upsert_listing`), so dedupe/merge rules apply and no fields are fabricated.
- **UI (HTMX)**: Listings page has a "URL ile ilan ekle" form posting to `/listings/import-url`; it returns an inline partial (`_import_result.html`) with success/error and a link to the listing.

## Password gate gotchas (verified Dec 2026)

- **One mechanism, no per-route checks.** `security.BasicAuthMiddleware` (pure ASGI) is installed by `create_app()` whenever `Config.auth_password` is set. HTTP Basic Auth; any username, only the password is checked, as SHA-256 digests through `secrets.compare_digest` (so non-ASCII passwords work). It runs before routing, so every route is gated by construction: pages, `/api/*`, WebSockets, and unknown paths (401, never 404, so existence is not revealed). Never add an inline auth check to a route. There are no `/login`/`/logout` routes any more (no page ever used them).
- **Public paths** are `/static/*`, `/sw.js` and `/manifest.webmanifest` (`security.EXEMPT_PATHS`/`EXEMPT_PREFIXES`): vendored assets and PWA files with no personal data, and browsers fetch the manifest *without* credentials. Everything else, `/api/health` included, needs the password. `test_every_route_is_behind_the_password` walks the route table, so a new route is covered automatically; a new public path needs an entry in the tuple and tests.
- **The bind check judges the effective host.** `main()` applies `serve --host/--port` to the `Config` (`dataclasses.replace`) *before* `create_app()`, and `create_app()` runs `check_bind_address(cfg.host, cfg.auth_password)` as its first statement, so a refused start never creates the database or spawns the catch-up scrape (it used to run last in the lifespan, and against the configured host only: `serve --host 0.0.0.0` started open). Loopback means `localhost` or any loopback IP via `ipaddress` (`::1` counts; the old `split(":")` check refused it). On `127.0.0.1` behind a public reverse proxy the check cannot know, so the password is needed there too (README says so).
- **The password is env-only** (`INTERNHUNT_AUTH_PASSWORD`): `load_config()` never reads `auth_password` from `config.yaml`, although the old error message and README claimed it did.
- **Other web pages** (`SameOriginMiddleware`): a non-GET request whose `Origin` is not this app gets 403, and without a password so does any `Host` that is not a loopback name (DNS rebinding, a public proxy without password). Tests without a password therefore need `TestClient(app, base_url="http://127.0.0.1")`.
- **No service worker any more**: the old one was cache-first and kept serving stale data. `sw.js` now only clears the caches and unregisters itself in browsers that still have it; keep the route.
- Basic Auth has no logout and the app has no lockout; the password travels on every request, so HTTPS or Tailscale only.

## Starting on Windows

- **`InternHunt.cmd` only calls `scripts/start.ps1`**, on one line: cmd.exe reads a batch file while it runs, and the update may replace it. PowerShell loads the whole script first.
- `start.ps1` first runs `internhunt open`: if this copy already runs, its page opens and nothing is updated, because running code would meet newer templates. Then `git pull --ff-only`, and `serve --open` even when the pull failed. Never stash, reset or merge there: the user edits `config.yaml`, and a blocked update must say so instead of touching their file.
- **Keep `.ps1` files ASCII** (tested): Windows PowerShell 5.1 reads them in the old codepage.
- `.github/workflows/windows.yml` runs the tests on Windows and starts `InternHunt.cmd` in a clone that is one commit behind. Nothing else tests the starter.
- **Two copies on one PC**: `main()` checks the port before it opens the database, asks `/api/health` for `db_path`, and refuses to start next to a copy with another database. Before, the second copy scraped into its own database while the browser showed the first one's.
- **The version lives in `pyproject.toml` only** (`internhunt.__version__` reads the package metadata).

## Task Scheduler gotchas (verified Dec 2026)

- `scripts/register_task.ps1 [-RunTime HH:mm] [-TaskName N] [-Unregister]`. Action: `uv run python -m internhunt scrape --triggered-by scheduled` in the project root. The working directory decides which `config.yaml` and `data\` the run uses. Per-user, Interactive logon, `RunLevel Limited`, so **no elevation is needed**; `StartWhenAvailable`, `MultipleInstances IgnoreNew`, allowed on battery, 2 h limit.
- The old script called cmdlets that do not exist (`New-ScheduledTaskOptions`, `Add-ComputerNameOption`), a nonexistent `-RandomlyAsSoonAsAvailable`, looked for `.venv` in `scripts\`, set no working directory, and demanded admin. `tests/test_scripts.py` parses the script and checks every command resolves, but a clean parse is not proof it registers or runs: it was verified for real (register, `Start-ScheduledTask`, a `scrape_runs` row with `triggered_by=scheduled`) against scratch copies, never the real database. Do the same after changing it, with a throwaway `-TaskName`.

## Sources

What is known about each site (terms, markup, limits, why an adapter does something odd) is in `src/internhunt/sources/NOTES.md`. **Read a site's part before touching its adapter**, and write new findings there, not here. All sources ship **disabled** in `DEFAULT_SOURCES` except Youthside and the page watcher; `config.yaml` switches them on.

- `scrape._adapter_options` maps a source id to its extra constructor arguments (`kockariyerim_companies`, `hirex_orgs`, `hrpeak_sites`, `db`, ...) and passes only the ones the adapter's `__init__` accepts. A new adapter that needs config goes there.
- Dedupe across sources: merge duplicates into one listing keeping a list of all source URLs. Dedupe key = URL + normalized company+title+location (`dedupe_key` has a UNIQUE index; empty URLs are exempt). Keep `first_seen` (drives "new since last run"); mark listings no longer found as `expired`, **never delete**.

### Listing fields (schema in `db.py`)

title, company, location, sources (list), source_urls (list), url, apply_url, posted_date, deadline, employment_type, description, contact_email, contact_phone, company_url, dedupe_key, first_seen, last_seen, status (new / saved / applied / interview / rejected / ignored / expired), notes; plus `kind`. The table also has an unused `starred` column: `repairs.py` turned stars into the status `saved` (`listing` | `page_change`).

Scrape status lives in `scrape_runs` / `scrape_sources` / `scrape_logs` (per-source status, counts, errors, log lines).

### UI views (all implemented in M1)

- Listings: filter sidebar (search, sort, city, source, status, "alakasızları göster"; collapses behind a button below 900px) + results grouped into sections by `sections.py` (closing within 7 days, page changes, new arrivals of the last 3 days, match, unsure, saved, applied, irrelevant, closed). Each listing is in exactly one section; sorting applies inside sections. The CSV export stays flat. The result count, active-filter summary and CSV link live in `_listing_list.html` so HTMX updates keep them correct.
- The source filter is multiple choice (checkbox chips): `source` is repeated in the query string and form, matches any of them, and none means all. `filters["source"]` is always a list.
- Sort dropdown sends one combined value (`sort=deadline:asc`), split by `_ui_filters()` in `app.py`; separate `sort`/`order` params still work.
- Collapsible sections carry `data-keep-open="<key>"`: `base.html` restores what the user opened or closed after each HTMX swap (the scrape panel re-renders every 3 s).
- **"Gizle" on a card** sets the status `ignored` and re-renders the list with an undo bar (`/listings/{id}/hide`, `/unhide`). The undo sends the old status as `was`, because the filter form that comes along already has a field named `status`.
- Detail: header with key facts, apply/original/save/status actions; description beside notes, contact (copy buttons) and record info.
- Scrape: current state + last success, "Şimdi tara" button that spawns the CLI subprocess (422 message when nothing runnable), live run panel polling `/scrape/refresh` every 3 s while running, run history with per-source rows and collapsed logs, read-only source overview (`_source_chips.html`, shared with Settings). Raw statuses/triggers are shown through `RUN_STATUS_LABELS`/`TRIGGER_LABELS`.
- Settings: read-only effective config (write-back not implemented yet).
- Dates: use the `format_date`, `format_datetime` (UTC to server-local), `days_until` and `days_left_label` filters, never raw ISO strings. `app.css` is linked with a content hash (`static_version`) so new markup never meets a cached old stylesheet.
- Styling: Pico v2.0.6; colours are semantic tokens in `static/app.css` mapped onto `--pico-*` variables, light/dark via `data-theme` (set in `<head>` before the stylesheets, persisted as `localStorage["internhunt-theme"]`). Scraped text is formatted at render time by the Jinja filters in `formatting.py` (`format_description`, `unescape_text`) - never mark scraped text `|safe`.
- Defaults — keywords: "makine mühendisliği stajı", "mechanical engineering intern", "staj", "otomotiv staj", "üretim mühendisliği staj", "yaz stajı", "stajyer". Cities (built-in; `config.yaml` has İstanbul and Kocaeli): İstanbul, Kocaeli, Bursa, İzmir, Sakarya, Ankara.

## Testing

- `tests/` uses a per-test temp DB (`conftest.py` wipes `INTERNHUNT_*` env vars, so tests never see your real environment).
- Adapter tests use **saved HTML fixtures** (no live requests) so selector breakage is detected without hitting sites — parsing, Cloudflare email decoding, dedupe. Youthall fixtures live in `tests/fixtures/youthall_*.html` (search grid, detail with JSON-LD, city filter panel, empty state); kariyer.net fixtures live in `tests/fixtures/kariyernet_*.html` (search cards, detail pages, empty state); youthside fixtures are the real redesigned talentpickup pages (`youthside_search.html`, `youthside_detail.html`). `httpx.MockTransport` simulates the network in adapter tests (including pagination, country-level location, and the LinkedIn detail circuit-breaker).
- Run the suite with `uv run pytest -q`.
