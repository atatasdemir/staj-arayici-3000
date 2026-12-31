# AGENTS.md

Personal internship finder for a mechanical engineering student in Turkey.
Keep this file in sync with the codebase. It runs on the user's Windows PC (from this checkout and as a portable .exe) and on their Android phone in Termux; each copy has its own database.

## Commands (PowerShell — all verified)

```powershell
uv sync                                  # install deps into .venv (Python 3.12)
uv run pytest                            # full test suite (the only verification step — no linter/typecheck is configured yet)
uv run pytest tests/test_db.py           # one test file
uv run pytest tests/test_db.py::test_init_creates_schema_with_wal   # one test
uv run python -m internhunt serve        # web UI + API on config host/port (default 127.0.0.1:8000)
uv run python -m internhunt serve --port 8123
uv run python -m internhunt scrape       # run enabled source adapters (the single scrape entry point)
uv run python -m internhunt scrape --source youthall   # one source, overrides config enablement
uv run python -m internhunt seed-demo    # insert demo data into an EMPTY db (development only)
uv build                                 # wheel/sdist — templates/static ship inside the package
.\scripts\build_exe.ps1                  # PyInstaller onefile -> dist\internhunt.exe (`build` dependency group)
.\scripts\register_task.ps1              # daily Task Scheduler job (no admin needed); -RunTime HH:mm, -ExePath <internhunt.exe> for the portable build, -Unregister to remove
$env:INTERNHUNT_AUTH_PASSWORD="..."; uv run python -m internhunt serve   # whole app behind HTTP Basic Auth (required for any non-loopback host)
```

- Scrape exit codes: `0` success, `1` partial (some source failed), `2` failed/bad usage.
- One-off config overrides: `$env:INTERNHUNT_PORT="9000"; uv run python -m internhunt serve`
- API docs at `/docs`, OpenAPI at `/openapi.json`.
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
- **No containers, no server deployment**: the user had the unused container, systemd and VPS files deleted (Dec 2026).

## Architecture

- One adapter per source in `src/internhunt/sources/`, behind a common interface: `search(keywords, locations) -> list[Listing]`. A new source = a new adapter only.
- Web server and scraper are **separate processes sharing one SQLite file** (WAL mode).
- **Sources scrape in parallel**: with more than one target and `max_workers > 1`, `run_scrape` runs each adapter in a `ThreadPoolExecutor` worker with its own `HttpClient`; otherwise it runs on the main thread, no pool. Workers only fetch (plus log lines and page-watcher baselines). Listing upserts and final source statuses happen on the main thread as each future completes, expiry after the last one. Upserts are last-writer-wins, so listings found by several sources are re-applied in config order at the end — keep merge results independent of completion order. An adapter sets `skip_expiry = True` when its result is partial or inconclusive.
- API-first: everything the UI does must also exist as a documented JSON REST API (OpenAPI) for a future native client.
- Frontend: server-rendered Jinja2 + HTMX + Pico.css (vendored in `static/`, no CDN, no build step). Mobile-first, responsive.
- Config precedence: built-in defaults → `config.yaml` → `INTERNHUNT_*` env vars (see `config.py` docstring for the full list; list vars accept JSON or `;`-separated).
- Security: bind `127.0.0.1` by default; optional single-user password (env var `INTERNHUNT_AUTH_PASSWORD` only) enforced as HTTP Basic Auth by one middleware in front of every route, **required whenever the effective bind address (`serve --host` included) is not loopback** — the DB holds personal notes and application statuses. Details and the public-path list: "Password gate gotchas".

## Directory layout

```
.
├── config.yaml              # committed defaults, no secrets
├── config.example.yaml      # bundled into the .exe, copied beside it as config.yaml on first run
├── internhunt.spec          # PyInstaller onefile spec
├── scripts/                 # build_exe.ps1 + pyinstaller_entry.py, register_task.ps1
├── pyproject.toml, uv.lock  # uv-managed; deps + pytest config
├── .gitattributes           # forces LF everywhere (.bat/.cmd -> CRLF)
├── data/                    # SQLite DB (gitignored, created on first run)
├── src/internhunt/
│   ├── __main__.py          # CLI: `serve`, `scrape` (single entry point), `seed-demo`
│   ├── config.py            # defaults -> config.yaml -> env; project_root() resolution
│   ├── db.py                # Database class, schema, filters, dedupe key, run/source status
│   ├── scrape.py            # engine: run_scrape, upsert/expire, subprocess spawn
│   ├── app.py               # create_app() factory + server-rendered UI routes
│   ├── api.py               # JSON REST under /api (OpenAPI)
│   ├── security.py          # BasicAuthMiddleware (password gate), SameOriginMiddleware, bind-address guard
│   ├── schemas.py           # pydantic response/request models
│   ├── import_url.py        # add listing by URL
│   ├── repairs.py           # one-time fixes of stored rows
│   ├── fake.py              # demo listings + demo scrape runs (`seed-demo` only)
│   ├── text.py              # fold()/strip_diacritics(): Turkish-aware text matching, used everywhere
│   ├── relevance.py         # read-time relevance score + hiding of off-topic listings
│   ├── sources/             # base (interface+HttpClient), parsing (shared HTML/JSON-LD/date/city helpers), one module per adapter, registry
│   ├── sections.py          # groups listings into the sections of the listings page, and folds a company with many listings into one entry
│   ├── templates/           # base, listings, _listing_list, detail, _detail, scrape, _scrape_panel, _source_chips, settings
│   └── static/              # pico.min.css, htmx.min.js (vendored), app.css, icons/
├── tests/                   # conftest + one or more files per module and adapter
│   └── fixtures/            # saved pages and API answers of the scraped sites
```

## Milestone 1 gotchas (verified the hard way)

- **Demo seed**: `python -m internhunt seed-demo` (or `seed_demo_data`/`INTERNHUNT_SEED_DEMO_DATA`) inserts ~14 fake listings, one `page_change` entry, and two demo scrape runs (`triggered_by='demo'`, one with an HTTP 429 error log) so every view has data — it refuses to run on a non-empty DB. Fresh DBs stay **empty** now that real scrapers exist. Demo contacts use the reserved `example.com` domain.
- **Form parsing needs `python-multipart`** (already a dependency) — `await request.form()` crashes without it; the failure shows up as an `AssertionError` deep in starlette, not an import error.
- **One SQLite connection per operation**: FastAPI runs sync handlers in a worker thread and the scraper writes from per-source worker threads, so never share a `sqlite3.Connection` (on `app.state` or anywhere else); use `Database.connection()` (WAL + `busy_timeout` are set there). That is the whole thread-safety story — no lock needed.
- **Windows console codepages**: non-ASCII in `print()` can crash startup (cp1252 can't encode `→`). `__main__.py` reconfigures stdout/stderr with `errors="replace"`; keep new console output ASCII-safe.
- **CSV export is UTF-8 with BOM** (`utf-8-sig`) so Turkish text survives Excel.
- **HTMX pattern**: mutations POST to UI routes that return fresh partials; `#listing-list` and `#detail-content` re-fetch via the `listingsChanged` body event. API `PATCH /api/listings/{id}` also sends `HX-Trigger: listingsChanged`.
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

## Milestone 2 gotchas (verified the hard way)

- **Youthall ToS vs robots.txt**: robots.txt allows the jobs pages, but the user agreement §14.4 prohibits "collecting data by means of bots, scrapers or similar automated tools" (§11.6 bulk extraction too). Per the hard rule (check terms before enabling) and the user's decision, the adapter is **implemented but ships disabled** in `config.yaml` (and `DEFAULT_SOURCES["youthall"] = False`, so even a missing config.yaml cannot enable it). Enabling it is a knowing act; document any future adapter's ToS status here the same way.
- **Data comes from JSON-LD, presentation from the card**: detail pages embed schema.org `JobPosting` (title, HTML description, `datePosted`, `validThrough`, `employmentType`, `hiringOrganization.sameAs` → company site, `jobLocation`). Search cards (`div.jobs > a` inside `#internshipsGrid`) supply the display location (keeps `dedupe_key` stable), the readable employment label (`fa-briefcase` tag), the company as logo-alt fallback, and a snippet when the detail fetch fails. Merge rules live in `_merge()` in `youthall.py`.
- **City ids are parsed, never guessed**: the filter panel's `city[]` inputs (numeric id + Turkish label) are read from the first list response; configured cities are NFKD-folded to match (`İstanbul` ↔ `Istanbul`). The list is then re-fetched **with** `city[]` (the map is only known after that first response). If the panel cannot be parsed: log a warning and list unfiltered — broader results beat none.
- **Never send `query=`** (verified live Dec 2026): Youthall's search returns nothing for multi-word queries and even `query=staj` misses most internships. The adapter lists all internships for the configured cities once and stores them, except titles that no description could lift over the relevance threshold (`can_be_relevant()`); those cost no detail request.
- **Pagination**: 18 cards a page; follow the `rel="next"` link, which keeps the `type[]`/`city[]` filters. A later page failing keeps the earlier cards and sets `skip_expiry`.
- **Valid empty vs. broken**: an empty list is `#internshipsGrid` present and empty + a `c-jobs-empty` block. That is a warning and `[]`, with `skip_expiry = True`, which makes `run_scrape` skip expiry for the source (otherwise a successful `[]` would expire all its `new`/`saved` listings). A page with no cards and no empty-state marker raises `SourceError`. Individual detail failures degrade to card data with a warning instead (never lose a card).
- **Contacts**: youthall listings expose no e-mail/phone in the job text — extraction runs only over the JSON-LD description and returns empty strings. Never widen the scan to the whole page (site footer e-mails would leak in) and never invent values.
- **Partly working sources**: when `search()` returns but could not read something (a watched page without text, a city without an id), call `self.report_problem()`: the source stays `success`, and the text shows in the run table's "Hata" column.
- **ASELSAN's page is an empty JavaScript shell** (checked 24 Dec 2026): its text comes from `webapi.aselsan.com/career/sections?menuSlug=...`, so its watcher entry sets `json_url`. Only `tr` texts are compared.
- **Subprocess contract**: the API/UI creates the `scrape_runs` row first (`status='running'`) and spawns `sys.executable -m internhunt scrape --run-id N --triggered-by manual` with `cwd=project_root()`, stdout/stderr → `DEVNULL` (progress lives in SQLite), env inherited, and `CREATE_NO_WINDOW` on Windows. `start_scrape_via_subprocess` creates the row itself - callers (including startup catch-up) must never pre-insert one. Orphaned `running` rows are marked failed by `fail_stale_runs`, called on app startup, on every scrape status check (UI panel + API run endpoints), before clearing history and before a new start: reaped when the recorded PID is dead, when no PID was recorded and the row is older than 30 min, or unconditionally after 6 h (PID reuse). The scraper logs its own PID (on Windows the venv launcher's PID differs). Never probe a PID with `os.kill(pid, 0)` on Windows. A live run yields **409** with its `run_id`. Tests stub `spawn_scrape_process` globally in `conftest.py` - the real CLI would open the real DB. No runnable source (enabled + has adapter) → **422** without creating a row.
- **Expiry rule**: only listings whose *every* source succeeded this run can be judged missing (a failed/skipped source means we don't know). Only `new` listings expire: every other status is the user's choice, and reviving would reset it to `new`. LinkedIn sets `skip_expiry` on every narrowed run, so its listings expire by age instead (`linkedin.expire_unseen_days`, `unseen_cutoffs` in `expire_missing`); `kind='page_change'` exempt; seen-again `expired` revives to `new` (a re-listed job must not stay stale). Never delete. Age never expires a listing whose deadline is still ahead. `expire_unseen_days` must stay well above `posted_within_days`: an older posting can no longer be seen again although it is open.
- **HTMX polling**: the scrape panel renders `hx-get="/scrape/refresh" hx-trigger="every 3s"` **only while a run is running** — an idle panel has no `hx-get` at all (otherwise HTMX's default trigger would fire it on every click). When the polled response returns an idle panel, polling stops by itself.
- **Adapter registry**: `sources/ADAPTERS` maps id → `"module:Class"` string and is imported lazily (config → sources must stay cycle-free). `run_scrape` skips unknown adapters with a `skipped` row.
- **Politeness**: `HttpClient` sends a desktop browser UA + `Accept-Language: tr-TR`, sleeps `uniform(delay_min, delay_max)` before every attempt, retries 429/5xx/connect errors 3× with exponential backoff + jitter (honors `Retry-After`, capped 60 s), and treats other 4xx as immediate `HttpStatusError` (a `SourceError` with `status_code`). Per request, `get(delay=...)` overrides the pause and `get(no_retry={...})` makes the listed statuses fail without retrying. `sleep`/`rng`/`transport` are injectable — tests use `httpx.MockTransport` with committed fixtures and zero network.

## Milestone 3 gotchas (verified the hard way)

- **Kariyer.net robots.txt vs terms**: `robots.txt` (checked live) allows job pages and disallows personal areas, `/filtre*`, some query variants (`*?copilot*`, `*?ckw*`), and fully blocks Baiduspider. The terms pages checked (`/genel-kosullar`, `/sozlesme/kullanim-kosullari`, `/yardim/kullanim-kosullari`) returned PerimeterX 403 / 404 challenge pages, so the terms body could not be extracted/verified. Consistent with the M3 rule and Youthall precedent, the adapter is **implemented but ships disabled** in `config.yaml` and `DEFAULT_SOURCES["kariyernet"] = False`; enable knowingly.
- **Live WAF block**: a polite live GET to `/is-ilanlari?kw=staj&ct=34` returned HTTP 403 (PerimeterX). The adapter does **not** bypass WAF/CAPTCHA/login walls; `HttpClient` surfaces non-retryable 4xx as `SourceError`, which the scrape engine records in `scrape_sources`/`scrape_logs` without crashing other sources.
- **Search URL/params are fixture-verified**: search is server-rendered HTML at `/is-ilanlari` with `kw=<keyword>` and `ct=<cityId>` (fixture links also show `cp=` pagination). Do not guess params; selectors/URL patterns live only in `sources/kariyernet.py`.
- **Known city ids are fixed (`CITY_IDS`)**: İstanbul 34 + 82 (two sides), Kocaeli 41, taken from the saved page and searched one id per request. Other cities are looked up as follows.
- **City ids come from the page, not guesses**: the saved search fixture has no `<option>` city panel, but each card carries `cityId`/`cityName` attrs. `parse_city_map()` prefers option values when present and falls back to card attrs (stripping suffixes like `(Avr.)`). Configured cities are NFKD-folded; unmatched names are logged; the first keyword is refetched with `ct` once the map is known.
- **Card/detail parsing**: cards are `div[data-test="ad-card"]` blocks (anchor `data-test="ad-card-item"`, title `ad-card-title`, company `subtitle`, location `location`, work model `work-model`). Detail pages expose `job-title`, `company-name`, `company-location`, `qualifications-and-job-description`, `closingDate`/`lastPublishDate` attrs. Detail content wins over card content where appropriate; card keeps display location/work model; detail failures degrade to card-only listings with a warning.
- **Contacts**: kariyer.net listings do not expose contact e-mail/phone in job text in the inspected fixtures; extraction runs only over the description text and returns empty strings when nothing is found. Never scan the whole page/footer and never invent values.
- **Internship post-filter**: `has_internship_signal()` on title/employment_type, applied to card titles before any detail fetch; raw/dropped/kept counts are logged. The matcher is shared by kariyernet, eleman and linkedin (`has_internship_signal()` in `sources/base.py`; each adapter passes its own signal list). `intern` is matched as a whole word (`International`, `Internal`, `İnternet` must not pass) - never match signals by plain substring.
- **Tests**: `tests/test_kariyernet.py` uses committed fixtures (`tests/fixtures/kariyernet_*.html`) and `httpx.MockTransport` only (no live network). Covers search parsing, empty state, city-map parsing/matching, detail parsing, contact extraction, URL/param composition + city refetch, detail-failure fallback, zero-result failure, missing-keyword failure, and 403 blocked response.

## Milestone 4 gotchas (verified the hard way)

- **LinkedIn robots.txt vs ToS**: `robots.txt` (checked live) disallows `/jobs-guest/`, `/jobs?runSearch*`, and `/jobs/view/externalApply/` (plus many other paths). LinkedIn User Agreement / Professional Community Policies (checked live) prohibit scraping/copying the Services via bots/crawlers/browser plugins/add-ons or similar technology and prohibit bypassing/circumventing access controls. Consistent with M2/M3 rules, the adapter is **implemented but ships disabled** in `config.yaml` and `DEFAULT_SOURCES["linkedin"] = False`; enable knowingly.
- **Public/logged-out only, no bypass**: `sources/linkedin.py` uses only public logged-out pages (`https://www.linkedin.com/jobs/search?...` and public `/jobs/view/<slug-id>/` pages). It never logs in, never automates a LinkedIn account, never uses credentials/cookies, and never bypasses CAPTCHA/auth walls. On 429/403/999, authwall/checkpoint pages, or blocked search results it raises a clear `SourceError` (recorded in `scrape_sources`/`scrape_logs`) so other sources keep running.
- **Live inspection note**: live logged-out search page (`/jobs/search`) was inspectable and contained `base-search-card`/`data-entity-urn` job cards; guest endpoints (`/jobs-guest/...`) returned a 429 challenge in this environment and are robots-disallowed anyway, so the adapter does not call them. Public detail pages may also return 429/authwall; detail failures degrade to card-only data with a warning.
- **Selectors/URL patterns (one place)**: search URL + fixed params, card selectors (`base-search-card`, `base-search-card__title`, `base-search-card__subtitle`, `job-search-card__location`, `time[datetime]`, `/jobs/view/` href), and detail selectors (`top-card-layout__title`, `topcard__org-name-link`, `topcard__flavor--bullet`, `show-more-less-html__markup`, job criteria, OG/JSON-LD fallback) live only in `sources/linkedin.py`.
- **Contacts**: extracted only from actual description text via regex; empty when not present. Never invented.
- **Add-by-URL fallback** (no login/CAPTCHA bypass): `src/internhunt/import_url.py` fetches one pasted URL and parses it into a `Listing` without inventing missing fields.
  - LinkedIn public job URLs (`/jobs/view/...`, or a job list link with `currentJobId`) are normalized (tracking query stripped) and parsed with the LinkedIn parser.
  - Job pages of six scraped sites use that adapter's `parse_detail` (`_SITE_PARSERS`); their search pages are refused.
  - Other URLs use JobPosting JSON-LD, whose title is never cut. Without one, the page must contain an internship word.
  - The source is `manual`, not the site's id: the next scrape would otherwise close a listing its own search does not find. `expire_missing` ignores `manual` once a scraped source has found the listing too. Importing a stored listing only fills its gaps.
  - Blocked/authwall/unparseable/invalid URLs raise `ImportURLError` with a clear message.
  - The result is upserted via the normal scrape upsert path (`upsert_listing`), so dedupe/merge rules apply and no fields are fabricated.
- **API endpoint (OpenAPI)**: `POST /api/listings/import-url` body `{"url":"https://..."}` → `200 {"listing": <ListingOut>, "source": "linkedin"|"manual", "created": <bool>}`. Returns `422` with a clear detail when blocked/unparseable/invalid.
- **UI (HTMX)**: Listings page has a "URL ile ilan ekle" form posting to `/listings/import-url`; it returns an inline partial (`_import_result.html`) with success/error and a link to the listing.
- **Tests**: `tests/test_linkedin.py` uses saved fixtures (`tests/fixtures/linkedin_search.html`, `linkedin_detail.html`, `linkedin_authwall.html`, `generic_job_jsonld.html`) and `httpx.MockTransport` only (no live network). Covers URL normalization, public search parsing, detail parsing, authwall handling, adapter search/detail fallback, blocked/authwall search errors, detail circuit-breaker (first 429/authwall stops further `/jobs/view/` fetches), LinkedIn import, generic JSON-LD import, blocked/authwall/invalid/unparseable import errors, and API/UI add-by-URL flows.

## Live adapter repair gotchas (verified the hard way)

A live diagnostic pass found four adapters silently returning 0 listings. Root causes and fixes (all covered by fixture/MockTransport tests):

- **"0 listings" is three different problems — distinguish them in logs**: (a) *selector/URL breakage* (0 raw cards parsed → `SourceError`/warning naming the cause), (b) *over-filtering* (raw cards found, filter dropped them → log raw count + what was dropped), (c) *genuinely nothing open* (cards parsed, all closed/expired → explicit "the site currently has no open internships" warning). Every adapter now logs its **raw card count before any filtering**.
- **Youthside redesigned its markup**: the old `<article class="job-card">` grid is gone (0 `<article>` tags live). New server-rendered Tailwind cards are anchors to `/<slug>/ilanlar/<job-slug>` with an `h3` title, `bg-primary-50` employment badge, and `location_on`/`work`/`calendar_clock` Material-icon spans; company comes from JSON-LD `Organization` — detail pages have **no `JobPosting` JSON-LD**, so parse the `job-description` div + Detaylar list (`İlan Türü`/`Yayınlanma Tarihi`/`Son Başvuru`/`Çalışma Lokasyonları`). The "Hemen Başvur" button is a `giris-yap/?redirect_url=...` login redirect — never follow it; `apply_url` = the detail page.
- **No keyword filters on single-company/category pages**: on youthside, anbean (`/ilanlar/staj-ilanlari/`) and kampusum (`/staj-ilanlari`) every listing is already an internship. All are stored and the relevance score judges them; an earlier filter hid every other listing as soon as one matched a keyword.
- **City filters must not reject country-level locations**: kampusum details report `jobLocation` as a bare `"TR"`; `"istanbul" in "tr"` is False, so the only live listing was dropped. `is_country_level_location()` (in `sources/parsing.py`) keeps empty/bare-ISO-code/country-name locations; real cities outside the configured list are still filtered (and counted in the log).
- **Anbean is paginated**: only page 1 of `?page=N` (6-7 pages, ~120 cards) was fetched. The adapter walks pages until one adds nothing new (dedup by detail URL) and treats `HTTP 404` on a later page as the normal end of the list (info, not warning).
- **LinkedIn detail circuit breaker**: the first 429/403/999 or authwall/checkpoint on a `/jobs/view/` fetch stops ALL further detail fetches for the run (logged as warning) — hammering every card only deepens the rate limit. Search and detail breakers share `_is_block()`: the `HttpStatusError` status code, or a wall detected by `is_authwall()` (redirected to a wall path, or wall text in a body with no job content). Never substring-match error messages or URLs for this — job slugs contain company names (`intern-at-checkpoint-systems-...`). Detail fetches use the same `no_retry=BLOCK_STATUSES` as search, so the blocked request itself is sent once; other 5xx and network errors are still retried. Remaining listings are built from search-card data only. At most `MAX_DETAILS_PER_RUN` pages are opened per run, best title score first, and none for titles that stay hidden anyway. The card wins over the detail page for title, company, location and date.
- **LinkedIn search circuit breaker**: search queries after the first are paced `SEARCH_DELAY_SECONDS` (4–8 s, `search_delay=` overrides). The first 403/429/999 (sent with `no_retry`, never retried) or authwall/checkpoint on a search stops all further search queries *and* detail fetches for the run. Cards already found are returned card-only with `skip_expiry = True`; with none, it raises the clear "blocked … no bypass … use Add listing by URL" `SourceError`. An ordinary failed query (404, network) does not trip it but also sets `skip_expiry`.
- **Live sanity check (Dec 2026)**: kampusum 0→1, youthside 0→6, anbean walks 7 pages and reports 119/119 closed, LinkedIn search 429 → clear `SourceError`. Diagnostics are throwaway scripts in the repo root — delete them before finishing.

## Irrelevant-job flood repair gotchas (verified the hard way, Dec 2026)

A live DB inspection showed two sources flooding the DB with irrelevant listings (eleman: general full-time jobs from out-of-config cities; linkedin: US/foreign internships + Turkish full-time roles). Root causes and fixes (all covered by MockTransport tests):

- **Eleman's path search form silently falls back to the unfiltered generic list**: `/is-ilanlari/<city>-<query>` worked only for slugs the site knows (`stajyer-muhendis`); `_slug_city("İstanbul")` produced `i-stanbul`, and every configured keyword slug (`makine-muhendisligi-staji`, …) fell back to the same generic 30-card page — byte-identical across cities. That single bug injected the whole flood. The **GET form `?aranan=<query>&arandi=e` is the only form that really filters** (heading echoes the query; a nonsense query returns 0 cards; verified live). `build_search_url()` now builds only the GET form.
- **Eleman's `sehir` field does NOT filter server-side**: identical card sets with/without `&sehir=...` (verified live), so cities are enforced client-side (`location_matches_cities()`), never by looping city URLs — this also cut the search count from keywords×cities to one per keyword.
- **Eleman detail `<title>` structure**: `<job> - <city> - <company> - İlan No : <id> | Eleman.net`. Job titles may themselves contain ` - `, so `_parse_title_fields()` locates city/company relative to the `İlan No` marker (never by fixed index) — otherwise title segments like "Sabit Vardiya Aranıyor" leaked into `location`.
- **Two-stage filtering in `ElemanAdapter.search()`**: pre-filter on card data (`parse_cards` now extracts title/location/snippet from the `ilan_id_<id>` chunks) so irrelevant detail pages are never fetched, then post-filter on the parsed listing (signal in title/employment_type/description + city). Raw card count and both drop reasons are logged separately, so "0 listings" stays diagnosable.
- **LinkedIn search was not country-scoped**: the public `/jobs/search` returned US postings for Turkish keywords. `build_location_param()` now appends `, Türkiye` to configured cities (values already naming Türkiye/Turkey/TR pass through), and `f_E=1` (Internship experience level) is part of `SEARCH_FIXED_PARAMS`.
- **LinkedIn post-filters run twice** (on card data before any detail fetch, then on the merged listing): `has_internship_signal()` requires an internship word in the **title** (drops `Tesis Müdürü`, `Parts Production Manager`, …) and `location_ok()` keeps only configured cities / country-level TR / `Uzaktan, Türkiye` — a foreign country name anywhere in the location (`Birleşik Devletler`, `United States`, `Almanya`, …) rejects outright, whatever the config. Cards parsed but all filtered → empty list + warning (not an error), with separate drop counts logged.
- **Live re-check**: LinkedIn stayed 429-walled from this environment (clear `SourceError`, no bypass), so `f_E`/location scoping are verified via MockTransport; eleman GET-form behavior was verified live with one polite request per URL. Diagnostics are throwaway scripts — delete them before finishing.

## Relevance filter + LinkedIn pacing gotchas (Dec 2026)

A live DB had 69 open listings, ~48 of them off-topic (marketing, software, finance, HR, part-time "working student" roles), and LinkedIn hit 429 on the 7th of 12 searches every run.

- **Relevance is computed at read time, never stored** (`relevance.py`). `query_listings()` wraps `db.list_listings()` for the UI, `/api/listings` and the CSV export: it scores every row, hides `score < relevance.threshold` unless `show_irrelevant=true`, and handles `sort=relevance` in Python (the DB layer never sees either key). Changing the term lists in `config.yaml` re-scores the whole DB on the next request; scrapers keep storing everything.
- Title terms carry the weight; the description only adds a capped +2 when it names makine/mechanical engineering (generic "all departments" programs float up, but a long text can never rescue a marketing title). "Not a summer internship" terms (part time, working student, uzun dönem, long term, 6 months, MYO) subtract 2-3: a zorunlu staj is a full-time summer internship.
- Matching is on Turkish-folded text at word starts (suffixes still match); terms of 3 letters or less (`it`, `hr`, `ai`, `qa`, `rf`, `bd`) are whole-word only, and a space in a term also matches `-`/`_`/`/`. Never add a short term without that guard: "it" is in "with".
- Page changes and statuses saved/applied/interview/rejected are never hidden. `ListingOut` carries `relevance` (null for page changes), `relevance_reasons`, `relevant`; `ListingListOut.hidden` counts what was filtered out.
- **Kariyer.net pacing** (config `kariyernet:`): on 25 Dec 2026 the site began answering the first search with 403, on old and new code alike, after ten good runs, while the same page opened normally in the user's browser: the site seems to refuse the app itself, so pacing may not bring it back. A run now sends 6 of its 12 searches, opens at most `MAX_DETAILS_PER_RUN` (5) job pages, best titles first and none for postings stored with a description, and pauses 20 h after a 403/429. `SearchPacer` (`sources/pacing.py`) holds the rotation and cooldown for both this adapter and LinkedIn. Listings expire by age (`expire_unseen_days`), and only in runs where the source found something: a cooldown run returns `[]` and proves nothing (same for LinkedIn). Never change headers, cookies or addresses to get past the 403.
- **`linkedin.searches` and `kariyernet.searches`** (`{city: [keywords]}`) replace `keywords` x `cities` for that source, so a short list comes round sooner; the other sources still get `keywords` and `cities`. A Kariyer.net city without an id is reported and left out.
- **LinkedIn pacing** (config `linkedin:`, `LinkedInSettings`): with `db` + `settings` (the engine passes both, only if the adapter's `__init__` accepts them, so test doubles still work) a run sends at most `max_searches_per_run` searches, `search_delay_seconds` apart. `SearchPacer` orders them by last success (`query_history` in the `source_state` table), shuffled among equals. A failed search does not count as done and goes to the back for exactly one run, so it can't hold up the others or be starved. The history is saved after the detail fetches: a run killed midway loses its cards, so its searches must not count as done. (`next_query` rows from older versions are ignored.) A block also writes `blocked_until` (`cooldown_hours`); runs inside it send nothing, return `[]` with `skip_expiry`, and log a warning. `posted_within_days` adds `f_TPR=r<seconds>`; one search is one request whatever it returns, so this saves detail fetches, not searches. A run that does not cover every query, or that has a date filter, sets `skip_expiry` (so by default the engine never expires LinkedIn listings) and treats 0 cards as a warning, not a failure. Cards whose URL (or source URL) is already stored with a description get no `/jobs/view/` fetch. Without `db`/`settings` the adapter behaves as before (all queries, 4-8 s). This only sends fewer requests; it is not a workaround.
- Don't verify against a copy of a real DB with `create_app()` and a low `catch_up_hours`: the startup catch-up spawns the real CLI, which loads `config.yaml` (not your config object) and can scrape live sites. Use `catch_up_hours` large or the API/DB directly.

## Portable .exe gotchas (verified on a real build, Dec 2026)

- **Three different directories when frozen**: shipped read-only files are under `sys._MEIPASS/internhunt` (`assets_dir()`), `config.yaml` and `data/` live beside the .exe (`runtime_dir()`), and the CWD can be anything. Never open a shipped file via `__file__` or a relative path. Unfrozen, `runtime_dir()` is the CWD if it has a `config.yaml`, else the project root.
- **Adapters are imported by name**, so PyInstaller's import scan misses them; `internhunt.spec` adds every `sources/*.py` as a hidden import. Any other string-based import needs the same treatment, and it only fails in the built .exe.
- **The scrape child is `[exe, "scrape", ...]` with `PYINSTALLER_RESET_ENVIRONMENT=1`**: there is no `-m`, and without the reset a onefile child runs out of the server's unpacked temp folder, which is deleted when the server exits, even mid-scrape.
- **Releases**: `.github/workflows/windows-exe.yml` tests, builds and smoke-tests the .exe on a Windows runner for every PR that touches the app. On `main` it also publishes a GitHub release when the version in `pyproject.toml` has none yet (`uv version --bump minor` to raise it).
- **Two copies on one PC**: `main()` checks the port before it opens the database, asks `/api/health` for `db_path`, and refuses to start next to a copy with another database (or opens the page of the same one). Before, the second copy scraped into its own database while the browser showed the first one's.
- **The version lives in `pyproject.toml` only**: `internhunt.__version__` reads the package metadata, which `internhunt.spec` bundles with `copy_metadata`.
- **`config.example.yaml` is what a fresh .exe starts with**: its `sources` must equal `DEFAULT_SOURCES` (tested). Never bundle the working `config.yaml`, which may have ToS-restricted sources enabled.

## Password gate gotchas (verified Dec 2026)

- **One mechanism, no per-route checks.** `security.BasicAuthMiddleware` (pure ASGI) is installed by `create_app()` whenever `Config.auth_password` is set. HTTP Basic Auth; any username, only the password is checked, as SHA-256 digests through `secrets.compare_digest` (so non-ASCII passwords work). It runs before routing, so every route is gated by construction: UI, `/api/*`, `/docs`, `/openapi.json`, WebSockets, and unknown paths (401, never 404, so existence is not revealed). Never add an inline auth check to a route: the old cookie check in `api_list_listings` would have rejected valid Basic credentials. There are no `/login`/`/logout` routes any more (no page ever used them).
- **Public paths** are `/static/*`, `/sw.js` and `/manifest.webmanifest` (`security.EXEMPT_PATHS`/`EXEMPT_PREFIXES`): vendored assets and PWA files with no personal data, and browsers fetch the manifest *without* credentials. Everything else, `/api/health` included, needs the password. `test_every_route_is_behind_the_password` walks the route table (the OpenAPI schema supplies the nested `/api` router, whose `app.routes` entry is FastAPI-internal), so a new route is covered automatically; a new public path needs an entry in the tuple and tests.
- **The bind check judges the effective host.** `main()` applies `serve --host/--port` to the `Config` (`dataclasses.replace`) *before* `create_app()`, and `create_app()` runs `check_bind_address(cfg.host, cfg.auth_password)` as its first statement, so a refused start never creates the database or spawns the catch-up scrape (it used to run last in the lifespan, and against the configured host only: `serve --host 0.0.0.0` started open). Loopback means `localhost` or any loopback IP via `ipaddress` (`::1` counts; the old `split(":")` check refused it). On `127.0.0.1` behind a public reverse proxy the check cannot know, so the password is needed there too (README says so).
- **The password is env-only** (`INTERNHUNT_AUTH_PASSWORD`): `load_config()` never reads `auth_password` from `config.yaml`, although the old error message and README claimed it did.
- **Other web pages** (`SameOriginMiddleware`): a non-GET request whose `Origin` is not this app gets 403, and without a password so does any `Host` that is not a loopback name (DNS rebinding, a public proxy without password). Tests without a password therefore need `TestClient(app, base_url="http://127.0.0.1")`.
- **No service worker any more**: the old one was cache-first and kept serving stale `/api/listings`. `sw.js` now only clears the caches and unregisters itself in browsers that still have it; keep the route.
- Basic Auth has no logout and the app has no lockout; the password travels on every request, so HTTPS or Tailscale only.

## Task Scheduler gotchas (verified Dec 2026)

- `scripts/register_task.ps1 [-RunTime HH:mm] [-ExePath internhunt.exe] [-TaskName N] [-Unregister]`. Default action: `uv run python -m internhunt scrape --triggered-by scheduled` in the project root; with `-ExePath`: `internhunt.exe scrape --triggered-by scheduled` in the exe's folder. The working directory decides which `config.yaml` and `data\` the run uses. Per-user, Interactive logon, `RunLevel Limited`, so **no elevation is needed**; `StartWhenAvailable`, `MultipleInstances IgnoreNew`, allowed on battery, 2 h limit.
- The old script called cmdlets that do not exist (`New-ScheduledTaskOptions`, `Add-ComputerNameOption`), a nonexistent `-RandomlyAsSoonAsAvailable`, looked for `.venv` in `scripts\`, set no working directory, and demanded admin. `tests/test_scripts.py` parses the script and checks every command resolves, but a clean parse is not proof it registers or runs: it was verified for real (register, `Start-ScheduledTask`, a `scrape_runs` row with `triggered_by=scheduled`, both modes, exe path containing a space) against scratch copies, never the real database. Do the same after changing it, with a throwaway `-TaskName`.

## Company career page adapters (Dec 2026)

An audit of the 15 page watchers (Dec 2026) found most "career pages" are links to a shared board: Ford Otosan, Tofaş, Tüpraş, Otokar and TürkTraktör post on Koç Kariyerim; Mercedes-Benz Türk on Hirex; Brisa on Youthall; Kordsa on LinkedIn. Those watchers were removed from the config files (a hash of a link page never showed a listing). A second pass moved TUSAŞ and Roketsan to adapters and dropped Oyak Renault (its page only links to the Renault Group Workday board, which had no Türkiye jobs, and says student programs go to youth platforms). Remaining watchers: ASELSAN and FNSS (application windows only; FNSS's own portal kariyer.fnss.com.tr is login-only).

- All five new adapters ship **disabled** in `DEFAULT_SOURCES` (robots.txt allows the pages used; no terms of use could be found) and are enabled in `config.yaml`. Each module docstring lists the verified site facts.
- **Koç Kariyerim** (`kockariyerim.py`): `jobAdTypes=4` is the server-side "Staj" filter and returning 0 cards with `#totalJobAdCount` 0 is normal off-season. The full list is walked too, keeping only titles with an internship signal. Count missing *and* no cards = structure changed (`SourceError`). Card fields keep the dedupe key; the detail page fills deadline/description. The detail page names a recruiter: never store it. Optional `kockariyerim_companies` filter matches the card's short company name, folded.
- **Hirex** (`hirex.py`): one org page per slug (`hirex_orgs`, default `mercedes-benz-turk`), server-rendered `div.job-card` with `data-employment-type` (`INTERNSHIP`). No locations on cards, so cities/keywords never drop postings. Mercedes' "Summer Stars" link redirects to the org page when the program is closed.
- **Baykar** (`baykar.py`): JSON endpoints behind the career SPA — program types (a type named "… Staj" exists only while a season is open), then programs per type (12 a page, follow `next`). Drop `stop_application`/inactive/invisible programs. Season deadlines come from the `/tr/staj/` HTML. 141 programs means 141 detail pages on the first run; with `db` passed, programs already stored with a description are not fetched again (an empty description never overwrites a stored one). No open type = `[]` with `skip_expiry`.
- **TUSAŞ** (`tusas.py`): `kariyer.tusas.com/acik-pozisyonlarimiz` is a Livewire page whose first response is fully server-rendered (`a.oj-job-card`, count before "sonuç bulundu", `?q=` filters server-side). Deadlines look like "Ara, 31 2026" (Turkish month abbreviation first). The old board basvuru.tai.com.tr/jobs is now a login-only F5 portal: the detail page's "Hemen Başvur" link there is stored as `apply_url`, never fetched. More positions in the count than cards on the page = pagination appeared → warning + `skip_expiry`. SKY Discover (summer zorunlu staj) opens in March 2027 per `/sky`; it is not known yet whether it is posted on this list.
- **HRPeak** (`hrpeak.py`): generic for HRPeak portals (`hrpeak_sites`, default Roketsan). `/jobs` is a server-rendered ASP.NET table `table#C_G` (`tr.GR`/`tr.GAR`, `a.PL`, optional `span.location`, publish date). An empty portal was never seen live, so a page with no table and no `.job` links is a warning + `skip_expiry`, not an error. Detail `div.ilan` (`span.kurum` "ROKETSAN / İstanbul", `div.ilanMetni`); no deadline exists.
- TUSAŞ and HRPeak keep only internship-titled positions and never filter by city (single company, mostly Ankara); the counts of all positions are logged.
- ASELSAN's a Yetenek Yaz Stajı page is a client-rendered Next.js shell (3.8 KB, text comes from `/_next/data/<buildId>/...json`), so the plain-HTTP watcher cannot see its text. Its 2026 window was 27 Şubat - 31 Mart.
- `scrape._adapter_options` maps a source id to its extra constructor arguments (`kockariyerim_companies`, `hirex_orgs`, `hrpeak_sites`, `db`, ...) and passes only the ones the adapter's `__init__` accepts. A new adapter that needs config goes there.

## Sources

All ship **disabled** except Youthside and the page watcher.

| Adapter | Notes |
|---|---|
| `sources/youthall.py` | Lists all internships for the configured cities; details from JSON-LD. See Milestone 2. |
| `sources/kariyernet.py` | Server-rendered search + `data-test` markers. Detail pages are read again once the stored deadline has passed. See Milestone 3 and "Kariyer.net pacing". |
| `sources/linkedin.py` | Public logged-out pages only, two circuit breakers, paced searches. See Milestone 4 and "LinkedIn pacing". |
| `sources/anbean.py` | anbeankampus.co, paginated. When every card carries `Başvurular Tamamlandı` it returns `[]` with a warning: a real 0. |
| `sources/kampusum.py` | "BAŞVURU İÇİN" lines and the employer e-mail, decoded from Cloudflare's `data-cfemail`. "İlan Bitiş Tarihi" in the text wins over `validThrough`, which looks generated (posting date + 30 days). |
| `sources/eleman.py` | eleman.net, GET form only, cities filtered client-side (see flood gotchas). Refuses the app with 403 since 28 Dec 2026, from the first request on (same pattern as Kariyer.net): the first 403/429 ends the run and starts a 20 h cooldown. Never change headers, cookies or addresses to get past it. `validThrough` is **not** stored as deadline: in the saved page it is posting date + 10 days, and a wrong deadline would hide an open listing. |
| `sources/youthside.py` | One list page per company slug: `https://talentpickup.co/<slug>/ilanlar`. |
| `sources/kockariyerim.py`, `hirex.py`, `tusas.py`, `hrpeak.py`, `baykar.py` | See "Company career page adapters". |
| `sources/pagewatcher.py` | `config.yaml` list of `{name, url, optional css_selector or json_url}`. Hashes the page's text and creates a "page changed" entry with a diff. `script/style/noscript/template/svg` are removed first, and the hash ignores line order (TUSAŞ shuffles its cards per request). Stored hashes carry a version prefix (`v2:`): bump it when extraction or hashing changes, so old state is re-baselined silently |

- Pagewatcher seeds: ASELSAN, FNSS (no job list), and the summer program pages of TUSAŞ (SKY Discover) and Ford Otosan, which their adapters may never list. A change updates that page's one entry, but resets its `first_seen` and un-dismisses it. The new page state is saved in `after_store()`, once the entry is in the database.
- Dedupe across sources: merge duplicates into one listing keeping a list of all source URLs. Dedupe key = URL + normalized company+title+location (`dedupe_key` has a UNIQUE index; empty URLs are exempt). Keep `first_seen` (drives "new since last run"); mark listings no longer found as `expired`, **never delete**.

### Listing fields (schema in `db.py`)

title, company, location, sources (list), source_urls (list), url, apply_url, posted_date, deadline, employment_type, description, contact_email, contact_phone, company_url, dedupe_key, first_seen, last_seen, status (new / saved / applied / interview / rejected / ignored / expired), notes; plus `kind`. The table also has an unused `starred` column: `repairs.py` turned stars into the status `saved` (`listing` | `page_change`).

Scrape status lives in `scrape_runs` / `scrape_sources` / `scrape_logs` (per-source status, counts, errors, log lines).

### UI views (all implemented in M1)

- Listings: filter sidebar (search, sort, city, source, status, "alakasızları göster"; collapses behind a button below 900px) + results grouped into sections by `sections.py` (closing within 7 days, page changes, new arrivals of the last 3 days, match, unsure, saved, applied, irrelevant, closed). Each listing is in exactly one section; sorting applies inside sections. The API and CSV export stay flat. The result count, active-filter summary and CSV link live in `_listing_list.html` so HTMX updates keep them correct.
- The source filter is multiple choice (checkbox chips): `source` is repeated in the query string/form/API, matches any of them, and none means all. `filters["source"]` is always a list.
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
