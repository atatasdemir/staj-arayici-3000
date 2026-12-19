# AGENTS.md

Personal internship finder for a mechanical engineering student in Turkey.
Keep this file in sync with the codebase as milestones land.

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

- **Stop after each milestone** (see below) and let the user review before starting the next one.
- **Cross-platform only**: Python 3.12+ with uv; `pathlib` everywhere, no hardcoded paths, no POSIX-only calls, `.gitattributes` enforcing LF. Give all run instructions as **PowerShell** commands; no bash-only scripts.
- **Single scrape entry point**: `python -m internhunt scrape [--source X]`. The web "Scrape now" button launches this CLI as a **separate subprocess** and reads progress from DB status/log rows. **Never run Playwright inside the web server process** (Windows asyncio event-loop issues).
- **Scheduling is external**, not in-process: Windows Task Scheduler via a PowerShell script using `Register-ScheduledTask` (with "run as soon as possible after missed start"); Linux systemd timer + a cron line.
- **Startup catch-up**: if last successful scrape is older than N hours (default 20, configurable), trigger a scrape automatically on web app start. The user's PC is often not booted into Windows, so scheduled runs get missed.
- **Isolation**: a failure in one source must never crash the others. Record per-source errors in the DB and show them in the UI.
- **Never guess DOM**: inspect the real page/network requests before writing selectors; prefer JSON endpoints over HTML parsing. Keep each site's selectors and URL patterns in one place per adapter.
- **Never invent data**: contact info only from actual page text (regex + Turkish phrasing like "başvuru için", "CV'nizi ... adresine gönderin"). Leave empty if not found.
- **Scraping ethics**: personal use only; check robots.txt/terms per site before enabling its adapter; randomized delays, normal browser UA, caching, retries with backoff. LinkedIn = public logged-out pages only — never log in or automate the account. No CAPTCHA/login-wall bypassing anywhere. If blocked: degrade gracefully with a clear message plus an "add listing by URL" fallback (parses one pasted job link), never work around it.
- **No Indeed** adapter.
- **No containers for local runs**; Containerfile + compose are for the VPS only (must work with both Podman and Docker).

## Architecture

- One adapter per source in `src/internhunt/sources/`, behind a common interface: `search(keywords, locations) -> list[Listing]`. A new source = a new adapter only.
- Web server and scraper are **separate processes sharing one SQLite file** (WAL mode).
- **Sources scrape in parallel**: with more than one target and `max_workers > 1`, `run_scrape` runs each adapter in a `ThreadPoolExecutor` worker with its own `HttpClient`; otherwise it runs on the main thread, no pool. Workers only fetch (plus log lines and page-watcher baselines). Listing upserts and final source statuses happen on the main thread as each future completes, expiry after the last one. Upserts are last-writer-wins, so listings found by several sources are re-applied in config order at the end — keep merge results independent of completion order. An adapter sets `skip_expiry = True` when its result is partial or inconclusive.
- API-first: everything the UI does must also exist as a documented JSON REST API (OpenAPI) for a future native client.
- Frontend: server-rendered Jinja2 + HTMX + Pico.css (vendored in `static/`, no CDN, no build step). Mobile-first, responsive; PWA manifest + service worker arrive in milestone 7.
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
│   ├── security.py          # BasicAuthMiddleware (password gate) + bind-address guard
│   ├── schemas.py           # pydantic response/request models
│   ├── fake.py              # demo listings + demo scrape runs (`seed-demo` only)
│   ├── relevance.py         # read-time relevance score + hiding of off-topic listings
│   ├── sources/             # base (interface+HttpClient), youthall adapter, registry
│   ├── templates/           # base, listings, _listing_list, detail, _detail, scrape, _scrape_panel, settings
│   └── static/              # pico.min.css, htmx.min.js (vendored), app.css
├── tests/                   # conftest + test_config, test_db, test_app, test_youthall, test_scrape (84 tests)
│   └── fixtures/            # saved youthall.com HTML (search, detail, city panel, empty state)
```

## Milestone 1 gotchas (verified the hard way)

- **Demo seed**: `python -m internhunt seed-demo` (or `seed_demo_data`/`INTERNHUNT_SEED_DEMO_DATA`) inserts ~14 fake listings, one `page_change` entry, and two demo scrape runs (`triggered_by='demo'`, one with an HTTP 429 error log) so every view has data — it refuses to run on a non-empty DB. Fresh DBs stay **empty** now that real scrapers exist. Demo contacts use the reserved `example.com` domain.
- **Form parsing needs `python-multipart`** (already a dependency) — `await request.form()` crashes without it; the failure shows up as an `AssertionError` deep in starlette, not an import error.
- **One SQLite connection per operation**: FastAPI runs sync handlers in a worker thread and the scraper writes from per-source worker threads, so never share a `sqlite3.Connection` (on `app.state` or anywhere else); use `Database.connection()` (WAL + `busy_timeout` are set there). That is the whole thread-safety story — no lock needed.
- **Windows console codepages**: non-ASCII in `print()` can crash startup (cp1252 can't encode `→`). `__main__.py` reconfigures stdout/stderr with `errors="replace"`; keep new console output ASCII-safe.
- **CSV export is UTF-8 with BOM** (`utf-8-sig`) so Turkish text survives Excel.
- **HTMX pattern**: mutations POST to UI routes that return fresh partials; `#listing-list` and `#detail-content` re-fetch via the `listingsChanged` body event. API `PATCH /api/listings/{id}` also sends `HX-Trigger: listingsChanged`.
- Template context gets `status_labels`, `source_labels`, and `config` as Jinja globals (registered in `app.py`).

## Milestone 2 gotchas (verified the hard way)

- **Youthall ToS vs robots.txt**: robots.txt allows the jobs pages, but the user agreement §14.4 prohibits "collecting data by means of bots, scrapers or similar automated tools" (§11.6 bulk extraction too). Per the hard rule (check terms before enabling) and the user's decision, the adapter is **implemented but ships disabled** in `config.yaml` (and `DEFAULT_SOURCES["youthall"] = False`, so even a missing config.yaml cannot enable it). Enabling it is a knowing act; document any future adapter's ToS status here the same way.
- **Data comes from JSON-LD, presentation from the card**: detail pages embed schema.org `JobPosting` (title, HTML description, `datePosted`, `validThrough`, `employmentType`, `hiringOrganization.sameAs` → company site, `jobLocation`). Search cards (`div.jobs > a` inside `#internshipsGrid`) supply the display location (keeps `dedupe_key` stable), the readable employment label (`fa-briefcase` tag), the company as logo-alt fallback, and a snippet when the detail fetch fails. Merge rules live in `_merge()` in `youthall.py`.
- **City ids are parsed, never guessed**: the filter panel's `city[]` inputs (numeric id + Turkish label) are read from the first list response; configured cities are NFKD-folded to match (`İstanbul` ↔ `Istanbul`). The list is then re-fetched **with** `city[]` (the map is only known after that first response). If the panel cannot be parsed: log a warning and list unfiltered — broader results beat none.
- **Never send `query=`** (verified live Dec 2026): Youthall's search returns nothing for multi-word queries and even `query=staj` misses most internships. The adapter lists all internships for the configured cities once and filters client-side in `is_relevant()`: field terms from `cfg.keywords`, engineering, or "tüm bölümler"; sales/tourism/law *titles* are dropped first. Naive substring matching is wrong on real postings ("içerik üretimi", "tasarım ekipleri", company boilerplate about "software engineering", sales roles open to "tüm bölümlerden") — keep those cases in the tests when touching the filter. A posting whose description could not be read is kept.
- **Pagination**: 18 cards a page; follow the `rel="next"` link, which keeps the `type[]`/`city[]` filters. A later page failing keeps the earlier cards and sets `skip_expiry`.
- **Valid empty vs. broken**: an empty list is `#internshipsGrid` present and empty + a `c-jobs-empty` block. That is a warning and `[]`, with `skip_expiry = True`, which makes `run_scrape` skip expiry for the source (otherwise a successful `[]` would expire all its `new`/`saved` listings). A page with no cards and no empty-state marker raises `SourceError`. Individual detail failures degrade to card data with a warning instead (never lose a card).
- **Contacts**: youthall listings expose no e-mail/phone in the job text — extraction runs only over the JSON-LD description and returns empty strings. Never widen the scan to the whole page (site footer e-mails would leak in) and never invent values.
- **Subprocess contract**: the API/UI creates the `scrape_runs` row first (`status='running'`) and spawns `sys.executable -m internhunt scrape --run-id N --triggered-by manual` with `cwd=project_root()`, stdout/stderr → `DEVNULL` (progress lives in SQLite), env inherited, and `CREATE_NO_WINDOW` on Windows. `start_scrape_via_subprocess` creates the row itself - callers (including startup catch-up) must never pre-insert one. Orphaned `running` rows are marked failed by `fail_stale_runs`, called on app startup, on every scrape status check (UI panel + API run endpoints), before clearing history and before a new start: reaped when the recorded PID is dead, when no PID was recorded and the row is older than 30 min, or unconditionally after 6 h (PID reuse). The scraper logs its own PID (on Windows the venv launcher's PID differs). Never probe a PID with `os.kill(pid, 0)` on Windows. A live run yields **409** with its `run_id`. Tests stub `spawn_scrape_process` globally in `conftest.py` - the real CLI would open the real DB. No runnable source (enabled + has adapter) → **422** without creating a row.
- **Expiry rule**: only listings whose *every* source succeeded this run can be judged missing (a failed/skipped source means we don't know). Statuses `applied/interview/rejected` are protected; `kind='page_change'` exempt; seen-again `expired` revives to `new` (a re-listed job must not stay stale). Never delete.
- **HTMX polling**: the scrape panel renders `hx-get="/scrape/refresh" hx-trigger="every 3s"` **only while a run is running** — an idle panel has no `hx-get` at all (otherwise HTMX's default trigger would fire it on every click). When the polled response returns an idle panel, polling stops by itself.
- **Adapter registry**: `sources/ADAPTERS` maps id → `"module:Class"` string and is imported lazily (config → sources must stay cycle-free). `run_scrape` skips unknown adapters with a `skipped` row.
- **Politeness**: `HttpClient` sends a desktop browser UA + `Accept-Language: tr-TR`, sleeps `uniform(delay_min, delay_max)` before every attempt, retries 429/5xx/connect errors 3× with exponential backoff + jitter (honors `Retry-After`, capped 60 s), and treats other 4xx as immediate `HttpStatusError` (a `SourceError` with `status_code`). Per request, `get(delay=...)` overrides the pause and `get(no_retry={...})` makes the listed statuses fail without retrying. `sleep`/`rng`/`transport` are injectable — tests use `httpx.MockTransport` with committed fixtures and zero network.

## Milestone 3 gotchas (verified the hard way)

- **Kariyer.net robots.txt vs terms**: `robots.txt` (checked live) allows job pages and disallows personal areas, `/filtre*`, some query variants (`*?copilot*`, `*?ckw*`), and fully blocks Baiduspider. The terms pages checked (`/genel-kosullar`, `/sozlesme/kullanim-kosullari`, `/yardim/kullanim-kosullari`) returned PerimeterX 403 / 404 challenge pages, so the terms body could not be extracted/verified. Consistent with the M3 rule and Youthall precedent, the adapter is **implemented but ships disabled** in `config.yaml` and `DEFAULT_SOURCES["kariyernet"] = False`; enable knowingly.
- **Live WAF block**: a polite live GET to `/is-ilanlari?kw=staj&ct=34` returned HTTP 403 (PerimeterX). The adapter does **not** bypass WAF/CAPTCHA/login walls; `HttpClient` surfaces non-retryable 4xx as `SourceError`, which the scrape engine records in `scrape_sources`/`scrape_logs` without crashing other sources.
- **Search URL/params are fixture-verified**: search is server-rendered HTML at `/is-ilanlari` with `kw=<keyword>` and `ct=<cityId>` (fixture links also show `cp=` pagination). Do not guess params; selectors/URL patterns live only in `sources/kariyernet.py`.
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
  - LinkedIn public job URLs (`/jobs/view/...`) are normalized (tracking query stripped) and parsed with the LinkedIn parser.
  - Other URLs fall back to generic JobPosting JSON-LD, then OpenGraph/meta/title heuristics.
  - Blocked/authwall/unparseable/invalid URLs raise `ImportURLError` with a clear message.
  - The result is upserted via the normal scrape upsert path (`upsert_listing`), so dedupe/merge rules apply and no fields are fabricated.
- **API endpoint (OpenAPI)**: `POST /api/listings/import-url` body `{"url":"https://..."}` → `200 {"listing": <ListingOut>, "source": "linkedin"|"manual", "created": <bool>}`. Returns `422` with a clear detail when blocked/unparseable/invalid.
- **UI (HTMX)**: Listings page has a "URL ile ilan ekle" form posting to `/listings/import-url`; it returns an inline partial (`_import_result.html`) with success/error and a link to the listing.
- **Tests**: `tests/test_linkedin.py` uses saved fixtures (`tests/fixtures/linkedin_search.html`, `linkedin_detail.html`, `linkedin_authwall.html`, `generic_job_jsonld.html`) and `httpx.MockTransport` only (no live network). Covers URL normalization, public search parsing, detail parsing, authwall handling, adapter search/detail fallback, blocked/authwall search errors, detail circuit-breaker (first 429/authwall stops further `/jobs/view/` fetches), LinkedIn import, generic JSON-LD import, blocked/authwall/invalid/unparseable import errors, and API/UI add-by-URL flows.

## Live adapter repair gotchas (verified the hard way)

A live diagnostic pass found four adapters silently returning 0 listings. Root causes and fixes (all covered by fixture/MockTransport tests):

- **"0 listings" is three different problems — distinguish them in logs**: (a) *selector/URL breakage* (0 raw cards parsed → `SourceError`/warning naming the cause), (b) *over-filtering* (raw cards found, filter dropped them → log raw count + what was dropped), (c) *genuinely nothing open* (cards parsed, all closed/expired → explicit "the site currently has no open internships" warning). Every adapter now logs its **raw card count before any filtering**.
- **Youthside redesigned its markup**: the old `<article class="job-card">` grid is gone (0 `<article>` tags live). New server-rendered Tailwind cards are anchors to `/<slug>/ilanlar/<job-slug>` with an `h3` title, `bg-primary-50` employment badge, and `location_on`/`work`/`calendar_clock` Material-icon spans; company comes from JSON-LD `Organization` — detail pages have **no `JobPosting` JSON-LD**, so parse the `job-description` div + Detaylar list (`İlan Türü`/`Yayınlanma Tarihi`/`Son Başvuru`/`Çalışma Lokasyonları`). The "Hemen Başvur" button is a `giris-yap/?redirect_url=...` login redirect — never follow it; `apply_url` = the detail page.
- **Keyword filters must not starve single-company/category pages**: on youthside (per-slug pages), anbean (`/ilanlar/staj-ilanlari/`) and kampusum (`/staj-ilanlari`) every listing is already an internship — a configured keyword like "makine mühendisliği stajı" matches almost nothing real. Keywords are logged (informational) or, if they'd drop everything, the listings are kept with a warning (`keyword_hit()` in `base.py`).
- **City filters must not reject country-level locations**: kampusum details report `jobLocation` as a bare `"TR"`; `"istanbul" in "tr"` is False, so the only live listing was dropped. `is_country_level_location()` (in `kampusum.py`/`youthside.py`) keeps empty/bare-ISO-code/country-name locations; real cities outside the configured list are still filtered (and counted in the log).
- **Anbean is paginated**: only page 1 of `?page=N` (6-7 pages, ~120 cards) was fetched. The adapter walks pages until one adds nothing new (dedup by detail URL) and treats `HTTP 404` on a later page as the normal end of the list (info, not warning).
- **LinkedIn detail circuit breaker**: the first 429/403/999 or authwall/checkpoint on a `/jobs/view/` fetch stops ALL further detail fetches for the run (logged as warning) — hammering every card only deepens the rate limit. Search and detail breakers share `_is_block()`: the `HttpStatusError` status code, or a wall detected by `is_authwall()` (redirected to a wall path, or wall text in a body with no job content). Never substring-match error messages or URLs for this — job slugs contain company names (`intern-at-checkpoint-systems-...`). Detail fetches use the same `no_retry=BLOCK_STATUSES` as search, so the blocked request itself is sent once; other 5xx and network errors are still retried. Remaining listings are built from search-card data only.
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
- Page changes, starred listings and statuses saved/applied/interview/rejected are never hidden. `ListingOut` carries `relevance` (null for page changes), `relevance_reasons`, `relevant`; `ListingListOut.hidden` counts what was filtered out.
- **LinkedIn pacing** (config `linkedin:`, `LinkedInSettings`): with `db` + `settings` (the engine passes both, only if the adapter's `__init__` accepts them, so test doubles still work) a run sends at most `max_searches_per_run` searches, `search_delay_seconds` apart, starting at the cursor in the `source_state` table (`next_query`); the blocked query is first next run. A block also writes `blocked_until` (`cooldown_hours`); runs inside it send nothing, return `[]` with `skip_expiry`, and log a warning. A run that does not cover every query sets `skip_expiry`, so with the default budget LinkedIn listings are not expired by the engine. Cards whose URL (or source URL) is already stored with a description get no `/jobs/view/` fetch. Without `db`/`settings` the adapter behaves as before (all queries, 4-8 s). This only sends fewer requests; it is not a workaround.
- Don't verify against a copy of a real DB with `create_app()` and a low `catch_up_hours`: the startup catch-up spawns the real CLI, which loads `config.yaml` (not your config object) and can scrape live sites. Use `catch_up_hours` large or the API/DB directly.

## Portable .exe gotchas (verified on a real build, Dec 2026)

- **Three different directories when frozen**: shipped read-only files are under `sys._MEIPASS/internhunt` (`assets_dir()`), `config.yaml` and `data/` live beside the .exe (`runtime_dir()`), and the CWD can be anything. Never open a shipped file via `__file__` or a relative path. Unfrozen, `runtime_dir()` is the CWD if it has a `config.yaml`, else the project root.
- **Adapters are imported by name**, so PyInstaller's import scan misses them; `internhunt.spec` adds every `sources/*.py` as a hidden import. Any other string-based import needs the same treatment, and it only fails in the built .exe.
- **The scrape child is `[exe, "scrape", ...]` with `PYINSTALLER_RESET_ENVIRONMENT=1`**: there is no `-m`, and without the reset a onefile child runs out of the server's unpacked temp folder, which is deleted when the server exits, even mid-scrape.
- **`config.example.yaml` is what a fresh .exe starts with**: its `sources` must equal `DEFAULT_SOURCES` (tested). Never bundle the working `config.yaml`, which may have ToS-restricted sources enabled.

## Password gate gotchas (verified Dec 2026)

- **One mechanism, no per-route checks.** `security.BasicAuthMiddleware` (pure ASGI) is installed by `create_app()` whenever `Config.auth_password` is set. HTTP Basic Auth; any username, only the password is checked, as SHA-256 digests through `secrets.compare_digest` (so non-ASCII passwords work). It runs before routing, so every route is gated by construction: UI, `/api/*`, `/docs`, `/openapi.json`, WebSockets, and unknown paths (401, never 404, so existence is not revealed). Never add an inline auth check to a route: the old cookie check in `api_list_listings` would have rejected valid Basic credentials. There are no `/login`/`/logout` routes any more (no page ever used them).
- **Public paths** are `/static/*`, `/sw.js` and `/manifest.webmanifest` (`security.EXEMPT_PATHS`/`EXEMPT_PREFIXES`): vendored assets and PWA files with no personal data, and browsers fetch the manifest *without* credentials. Everything else, `/api/health` included, needs the password. `test_every_route_is_behind_the_password` walks the route table (the OpenAPI schema supplies the nested `/api` router, whose `app.routes` entry is FastAPI-internal), so a new route is covered automatically; a new public path needs an entry in the tuple and tests.
- **The bind check judges the effective host.** `main()` applies `serve --host/--port` to the `Config` (`dataclasses.replace`) *before* `create_app()`, and `create_app()` runs `check_bind_address(cfg.host, cfg.auth_password)` as its first statement, so a refused start never creates the database or spawns the catch-up scrape (it used to run last in the lifespan, and against the configured host only: `serve --host 0.0.0.0` started open). Loopback means `localhost` or any loopback IP via `ipaddress` (`::1` counts; the old `split(":")` check refused it). On `127.0.0.1` behind a public reverse proxy the check cannot know, so the password is needed there too (README says so).
- **The password is env-only** (`INTERNHUNT_AUTH_PASSWORD`): `load_config()` never reads `auth_password` from `config.yaml`, although the old error message and README claimed it did.
- **PWA under the gate (checked in Chromium).** `sw.js` pre-caches `/api/listings` on install; it installs and caches fine once the browser holds the credentials (the browser tool cannot answer the native prompt, so they were seeded with an XHR carrying credentials). The worker is cache-first, so a cached `/api/listings` is served without reaching the server. The manifest references `/static/icons/icon-*.png`, which were never committed (404), so the app cannot be installed until those exist, password or not.
- Basic Auth has no logout and the app has no lockout; the password travels on every request, so HTTPS or Tailscale only.

## Task Scheduler gotchas (verified Dec 2026)

- `scripts/register_task.ps1 [-RunTime HH:mm] [-ExePath internhunt.exe] [-TaskName N] [-Unregister]`. Default action: `uv run python -m internhunt scrape --triggered-by scheduled` in the project root; with `-ExePath`: `internhunt.exe scrape --triggered-by scheduled` in the exe's folder. The working directory decides which `config.yaml` and `data\` the run uses. Per-user, Interactive logon, `RunLevel Limited`, so **no elevation is needed**; `StartWhenAvailable`, `MultipleInstances IgnoreNew`, allowed on battery, 2 h limit.
- The old script called cmdlets that do not exist (`New-ScheduledTaskOptions`, `Add-ComputerNameOption`), a nonexistent `-RandomlyAsSoonAsAvailable`, looked for `.venv` in `scripts\`, set no working directory, and demanded admin. `tests/test_scripts.py` parses the script and checks every command resolves, but a clean parse is not proof it registers or runs: it was verified for real (register, `Start-ScheduledTask`, a `scrape_runs` row with `triggered_by=scheduled`, both modes, exe path containing a space) against scratch copies, never the real database. Do the same after changing it, with a throwaway `-TaskName`.

## Company career page adapters (Dec 2026)

An audit of the 15 page watchers (Dec 2026) found most "career pages" are links to a shared board: Ford Otosan, Tofaş, Tüpraş, Otokar and TürkTraktör post on Koç Kariyerim; Mercedes-Benz Türk on Hirex; Brisa on Youthall; Kordsa on LinkedIn. Those watchers were removed from the config files (a hash of a link page never showed a listing). Remaining watchers: Oyak Renault (Workday), TUSAŞ, ASELSAN, Roketsan, FNSS — candidates for their own adapters later.

- All three new adapters ship **disabled** in `DEFAULT_SOURCES` (robots.txt allows the pages used; no terms of use could be found) and are enabled in `config.yaml`. Each module docstring lists the verified site facts.
- **Koç Kariyerim** (`kockariyerim.py`): `jobAdTypes=4` is the server-side "Staj" filter and returning 0 cards with `#totalJobAdCount` 0 is normal off-season. The full list is walked too, keeping only titles with an internship signal. Count missing *and* no cards = structure changed (`SourceError`). Card fields keep the dedupe key; the detail page fills deadline/description. The detail page names a recruiter: never store it. Optional `kockariyerim_companies` filter matches the card's short company name, folded.
- **Hirex** (`hirex.py`): one org page per slug (`hirex_orgs`, default `mercedes-benz-turk`), server-rendered `div.job-card` with `data-employment-type` (`INTERNSHIP`). No locations on cards, so cities/keywords never drop postings. Mercedes' "Summer Stars" link redirects to the org page when the program is closed.
- **Baykar** (`baykar.py`): JSON endpoints behind the career SPA — program types (a type named "… Staj" exists only while a season is open), then programs per type (12 a page, follow `next`). Drop `stop_application`/inactive/invisible programs. Season deadlines come from the `/tr/staj/` HTML. 141 programs means 141 detail pages on the first run; with `db` passed, programs already stored with a description are not fetched again (an empty description never overwrites a stored one). No open type = `[]` with `skip_expiry`.
- `scrape._fetch_source` passes `kockariyerim_companies`/`hirex_orgs`/`db` only when the adapter's `__init__` accepts them (`_accepts`).

## Sources

| Adapter (M2+) | Notes |
|---|---|
| `sources/youthall.py` | youthall.com — **implemented in M2, ships disabled** (ToS prohibits scraping; see gotchas). Server-rendered, paginated `/en/jobs/?type[]=internship&type[]=mt_internship[&city[]=N]` with no `query` (keywords are applied client-side, see gotchas); city ids parsed from the page's filter panel; details from JSON-LD `JobPosting`; apply link `.../apply/`; company site from `hiringOrganization.sameAs`. No contact info exists in these listings — leave empty |
| `sources/kariyernet.py` | kariyer.net — **implemented in M3, ships disabled** (terms body not extractable: PerimeterX 403/404 on terms pages; live search also returned 403 WAF). robots.txt allows job pages. Server-rendered `/is-ilanlari?kw=...&ct=...` (fixture-verified); city ids parsed from page/card attrs; card/detail parsed via `data-test` markers. No contact info exposed in fixtures — extract only from description text, leave empty otherwise. On 403/block raises `SourceError` (recorded, no bypass). |
| `sources/linkedin.py` | **implemented in M4, ships disabled** (robots.txt disallows `/jobs-guest/` and `/jobs?runSearch*`; LinkedIn UA prohibits scraping/bots/circumvention). Public logged-out pages only (`/jobs/search`, `/jobs/view/...`), no login/account/cookies, no CAPTCHA/authwall bypass. Detail failures fall back to card data. **Circuit breakers**: the first 429/403/999/authwall on a search stops all further searches and details for the run (partial cards kept with `skip_expiry`; no cards → clear `SourceError`), and the first one on a `/jobs/view/` detail stops all further detail fetches (remaining listings are card-only). Search is Türkiye-scoped (`build_location_param()` appends `, Türkiye`; `f_E=1` Internship filter) and post-filtered twice (title internship signal + `location_ok()` city/foreign check — US/foreign listings rejected outright). Add-by-URL fallback supported (LinkedIn public job URL + generic JobPosting JSON-LD/OpenGraph). |
| `sources/anbean.py` | anbeankampus.co; skip listings past deadline. Internship list is **paginated** (`?page=N`, 6-7 pages / ~120 cards live): the adapter walks pages until one adds nothing new (404 = normal end of pagination, logged at info). Cards carry `Başvurular Tamamlandı` buttons — when every card is closed the adapter returns `[]` with an explicit "all N listing(s) are closed … the site currently has no open internships" warning (a real 0, not a selector failure). Raw card count is logged before filtering; a keyword miss on this dedicated staj page keeps the listings (logged). |
| `sources/kampusum.py` | Parse "BAŞVURU İÇİN" lines and employer email; emails are Cloudflare-obfuscated — decode from the HTML `data-cfemail` attribute before storing. **City filter must not reject country-level locations**: detail `jobLocation` can be a bare `TR` — `is_country_level_location()` treats empty/bare ISO-code/country-name locations as "cannot disprove the configured cities" and keeps them (otherwise the only live listing was dropped). Raw card count logged; keyword miss on the dedicated `/staj-ilanlari` page keeps listings (logged). |
| `sources/eleman.py` | eleman.net; searches only via the GET form `?aranan=<query>&arandi=e` (the old path form fell back to the unfiltered generic list — see flood gotchas). Cards parsed from `ilan_id_<id>` chunks (title/location/snippet); two-stage filter: internship signal (`staj/stajyer/intern/aday mühendis/long-term/uzun dönem`) in title/employment_type/description + `location_matches_cities()` client-side (the `sehir` param does not filter server-side). Detail location from JSON-LD `jobLocation`; page `<title>` parsed relative to the `İlan No` marker. |
| `sources/youthside.py` | Youthside/talentpickup platform. Config = list of company slugs; scrape `https://talentpickup.co/<slug>/ilanlar` (not the culture page). First slug: `anadolu-isuzu`. **Redesigned markup (verified live)**: no `<article class="job-card">` — server-rendered Tailwind cards are `<a href=".../ilanlar/<job-slug>">` with `h3` title, `bg-primary-50` employment badge, `location_on`/`work`/`calendar_clock` Material-icon spans; company comes from JSON-LD `Organization` (no `JobPosting` JSON-LD on detail pages — parse the `job-description` div + Detaylar list). Raw card count is logged before filtering; **keywords never drop cards** on single-company pages (logged as informational); city filter keeps empty/country-level locations. |
| `sources/kockariyerim.py` | Koç Kariyerim (all Koç Group companies). **Ships disabled.** Staj-type list + full list with internship-title filter, `rel=next` pagination, detail for deadline/description. See "Company career page adapters". |
| `sources/hirex.py` | Hirex org pages (`hirex_orgs`; Mercedes-Benz Türk). **Ships disabled.** Internship-type or internship-title cards only. |
| `sources/baykar.py` | Baykar JSON program API + season deadlines. **Ships disabled.** Skips stored details via `db`. |
| `sources/pagewatcher.py` | Generic watcher: `config.yaml` list of `{name, url, optional css_selector}`. Each run fetch page (Playwright if needed), extract region text, hash, compare to last stored hash; on change create a "page changed" entry linking to the URL with a text diff. `script/style/noscript/template/svg` are removed with BeautifulSoup before extraction, and the hash ignores line order (TUSAŞ shuffles its cards per request). Stored hashes carry a version prefix (`v2:`): bump it when extraction or hashing changes, so old state is re-baselined silently |

- Pagewatcher seeds (trimmed Dec 2026; companies on a shared board moved to its adapter): Oyak Renault, TUSAŞ, ASELSAN, Roketsan, FNSS.
- Reminders (not scraping) live in `config.yaml` and `/api/config`; they are **not rendered in the UI** (banner removed Dec 2026). Example: Ulusal Staj Programı (ulusalstajprogrami.iskur.gov.tr, opens ~January, e-Devlet login).
- Dedupe across sources: merge duplicates into one listing keeping a list of all source URLs. Dedupe key = URL + normalized company+title+location (`dedupe_key` has a UNIQUE index; empty URLs are exempt). Keep `first_seen` (drives "new since last run"); mark listings no longer found as `expired`, **never delete**.

### Listing fields (schema in `db.py`)

title, company, location, sources (list), source_urls (list), url, apply_url, posted_date, deadline, employment_type, description, contact_email, contact_phone, company_url, dedupe_key, first_seen, last_seen, status (new / saved / applied / interview / rejected / ignored / expired), notes, starred; plus `kind` (`listing` | `page_change`).

Scrape status lives in `scrape_runs` / `scrape_sources` / `scrape_logs` (per-source status, counts, errors, log lines).

### UI views (all implemented in M1)

- Listings: filter by source, city, keyword, status, "new only", starred; sortable (links preserve filters); card list on mobile; "page changed" entries labeled; CSV export of the current filtered view.
- Detail: full description, contact fields with copy buttons, "open original" link, status dropdown, notes box.
- Scrape: last successful scrape time, source list (config enablement + adapter availability), "Şimdi tara" button that spawns the CLI subprocess (422 message when nothing runnable), live run panel polling `/scrape/refresh` every 3 s while running, run history with per-source rows + error logs. Settings toggles are read-only (write-back is milestone 7).
- Settings: read-only effective config (write-back not implemented yet).
- Styling: Pico v2.0.6; colours are semantic tokens in `static/app.css` mapped onto `--pico-*` variables, light/dark via `data-theme` (set in `<head>` before the stylesheets, persisted as `localStorage["internhunt-theme"]`). Scraped text is formatted at render time by the Jinja filters in `formatting.py` (`format_description`, `unescape_text`) - never mark scraped text `|safe`. `sw.js` is cache-first: never pre-cache HTML pages.
- Defaults — keywords: "makine mühendisliği stajı", "mechanical engineering intern", "staj", "otomotiv staj", "üretim mühendisliği staj", "tasarım mühendisliği staj". Cities: İstanbul, Kocaeli, Bursa, İzmir, Sakarya, Ankara.

## Testing

- `tests/` uses a per-test temp DB (`conftest.py` wipes `INTERNHUNT_*` env vars, so tests never see your real environment).
- Adapter tests use **saved HTML fixtures** (no live requests) so selector breakage is detected without hitting sites — parsing, Cloudflare email decoding, dedupe. Youthall fixtures live in `tests/fixtures/youthall_*.html` (search grid, detail with JSON-LD, city filter panel, empty state); kariyer.net fixtures live in `tests/fixtures/kariyernet_*.html` (search cards, detail pages, empty state); youthside fixtures are the real redesigned talentpickup pages (`youthside_search.html`, `youthside_detail.html`). `httpx.MockTransport` simulates the network in adapter tests (including pagination, country-level location, and the LinkedIn detail circuit-breaker).
- Current suite: **616 tests** (`uv run pytest -q`).

## Milestones (stop after each, let the user review)

1. ✅ **Done**: DB layer (WAL, full schema), FastAPI app + OpenAPI, responsive UI with demo data, config handling, tests, PowerShell run instructions.
2. ✅ **Done**: scraper CLI (`python -m internhunt scrape`, exit codes 0/1/2), `SourceAdapter`/`HttpClient` interface, Youthall adapter (ToS → ships disabled), upsert/dedupe/expiry engine, per-source isolation + SQLite status/logs, `POST /api/scrape` 202/409/422 spawning the CLI subprocess, HTMX live panel, `seed-demo` CLI, fixtures + 84 tests.
3. ✅ **Done**: kariyer.net adapter (`sources/kariyernet.py`, ships disabled by default; ToS body not extractable due PerimeterX 403/404, live search 403 WAF). robots.txt checked; fixture-verified search (`kw`/`ct`) + card/detail parsing; contacts extracted only from description text; 403/block surfaces as `SourceError` (no bypass). Registered in config/registry/UI; tests in `tests/test_kariyernet.py` with saved fixtures + `httpx.MockTransport` (no live network).
4. ✅ **Done**: LinkedIn adapter (`sources/linkedin.py`, ships disabled by default; robots.txt disallows jobs-guest/runSearch, UA prohibits scraping/circumvention). Public logged-out search/detail parsing only; no login/account/cookies; no CAPTCHA/authwall bypass; 429/403/999/authwall => clear `SourceError`, detail failures fall back to card data. Add-by-URL fallback (`src/internhunt/import_url.py`) + `POST /api/listings/import-url` + Listings UI form (HTMX) for LinkedIn public job URLs and generic JobPosting JSON-LD/OpenGraph pages; blocked/unparseable returns clear 422/UI error. Tests in `tests/test_linkedin.py` with saved fixtures + `httpx.MockTransport`.
5. ✅ **Done**: Anbean, Kampüsüm (email decoding), Eleman.net adapters + cross-source merging.
6. ✅ **Done**: Youthside (Anadolu Isuzu first) + page watcher with seeded company list. 147 tests pass.
7. ✅ **Done**: dedupe tuning with Turkish NFKD normalization (`_norm_turkish()` in `db.py`), "new since last run" highlighting (`since` parameter in `list_listings`/API), startup catch-up trigger in `app.py` lifespan (checks `catchup_hours`, auto-spawns CLI if stale), optional single-user password auth (`INTERNHUNT_AUTH_PASSWORD` + bind-address guard; the cookie login/logout routes and the unwired `AuthMiddleware` this line used to claim never worked end to end and were replaced by `BasicAuthMiddleware`, see "Password gate gotchas"), PWA `manifest.webmanifest` + service worker registering in `base.html`, dismissible reminders banner in UI + Settings page, PowerShell `scripts/register_task.ps1`, systemd unit+timer+cron sample, full `README.md` with 5 sections (Windows local run, Task Scheduler, Container/Podman+Docker, VPS behind Caddy/HTTPS, Tailscale private). All 162 tests pass.
8. Optional: push notifications (ntfy or Telegram bot) after each scheduled run.

## README sections to write (milestone 7)

Local run on Windows (PowerShell) → Task Scheduler setup → container run → VPS Linux deployment behind reverse proxy with HTTPS (Caddy) → keeping it private via Tailscale instead of public exposure.
