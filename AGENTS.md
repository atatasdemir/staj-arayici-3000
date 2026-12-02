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
uv build                                 # wheel/sdist — templates/static ship inside the package
```

- One-off config overrides: `$env:INTERNHUNT_PORT="9000"; uv run python -m internhunt serve`
- API docs at `/docs`, OpenAPI at `/openapi.json`.
- First run creates `data/internhunt.db` (gitignored) and seeds demo data.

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
- API-first: everything the UI does must also exist as a documented JSON REST API (OpenAPI) for a future native client.
- Frontend: server-rendered Jinja2 + HTMX + Pico.css (vendored in `static/`, no CDN, no build step). Mobile-first, responsive; PWA manifest + service worker arrive in milestone 7.
- Config precedence: built-in defaults → `config.yaml` → `INTERNHUNT_*` env vars (see `config.py` docstring for the full list; list vars accept JSON or `;`-separated).
- Security: bind `127.0.0.1` by default; optional single-user password auth (env var `INTERNHUNT_AUTH_PASSWORD`, session cookie), **required whenever configured for non-local access** — the DB holds personal notes and application statuses. Auth lands in milestone 7.

## Directory layout

```
.
├── config.yaml              # committed defaults, no secrets
├── pyproject.toml, uv.lock  # uv-managed; deps + pytest config
├── .gitattributes           # forces LF everywhere (.bat/.cmd -> CRLF)
├── data/                    # SQLite DB (gitignored, created on first run)
├── src/internhunt/
│   ├── __main__.py          # CLI: `serve` (the `scrape` command arrives in M2)
│   ├── config.py            # defaults -> config.yaml -> env; project_root() resolution
│   ├── db.py                # Database class, schema, filters, dedupe key
│   ├── app.py               # create_app() factory + server-rendered UI routes
│   ├── api.py               # JSON REST under /api (OpenAPI)
│   ├── schemas.py           # pydantic response/request models
│   ├── fake.py              # demo listings + demo scrape runs (fresh DB only)
│   ├── sources/             # SOURCE_LABELS registry; adapters land in M2+
│   ├── templates/           # base, listings, _listing_list, detail, _detail, scrape, settings
│   └── static/              # pico.min.css, htmx.min.js (vendored), app.css
└── tests/                   # conftest + test_config, test_db, test_app (45 tests)
```

## Milestone 1 gotchas (verified the hard way)

- **Demo seed**: the first DB creation inserts ~14 fake listings, one `page_change` entry, and two demo scrape runs (`triggered_by='demo'`, one with an HTTP 429 error log) so every view has data. Set `seed_demo_data: false` in `config.yaml` once real scrapers land (M2). Demo contacts use the reserved `example.com` domain.
- **Form parsing needs `python-multipart`** (already a dependency) — `await request.form()` crashes without it; the failure shows up as an `AssertionError` deep in starlette, not an import error.
- **One SQLite connection per request**: FastAPI runs sync handlers in a worker thread, so never hold a shared `sqlite3.Connection` on `app.state`; use `Database.connection()` (WAL + `busy_timeout` are set there).
- **Windows console codepages**: non-ASCII in `print()` can crash startup (cp1252 can't encode `→`). `__main__.py` reconfigures stdout/stderr with `errors="replace"`; keep new console output ASCII-safe.
- **CSV export is UTF-8 with BOM** (`utf-8-sig`) so Turkish text survives Excel.
- **HTMX pattern**: mutations POST to UI routes that return fresh partials; `#listing-list` and `#detail-content` re-fetch via the `listingsChanged` body event. API `PATCH /api/listings/{id}` also sends `HX-Trigger: listingsChanged`.
- Template context gets `status_labels`, `source_labels`, and `config` as Jinja globals (registered in `app.py`).

## Sources

| Adapter (M2+) | Notes |
|---|---|
| `sources/youthall.py` | youthall.com |
| `sources/kariyernet.py` | kariyer.net |
| `sources/linkedin.py` | Public logged-out pages only; add-by-URL fallback |
| `sources/anbean.py` | anbeankampus.co; skip listings past deadline |
| `sources/kampusum.py` | Parse "BAŞVURU İÇİN" lines and employer email; emails are Cloudflare-obfuscated — decode from the HTML `data-cfemail` attribute before storing |
| `sources/eleman.py` | eleman.net; "stajyer mühendis" searches by city |
| `sources/youthside.py` | Youthside/talentpickup platform. Config = list of company slugs; scrape `https://talentpickup.co/<slug>/ilanlar` (not the culture page). First slug: `anadolu-isuzu`. Check which of the pagewatcher companies below also use this platform and add them as slugs |
| `sources/pagewatcher.py` | Generic watcher: `config.yaml` list of `{name, url, optional css_selector}`. Each run fetch page (Playwright if needed), extract region text, hash, compare to last stored hash; on change create a "page changed" entry linking to the URL with a text diff |

- Pagewatcher seeds (verify current career/internship URLs first): Ford Otosan, Mercedes-Benz Türk, TOFAŞ, Oyak Renault, Togg, TUSAŞ, ASELSAN, Roketsan, Baykar.
- Reminders (not scraping) live in `config.yaml`, shown in the UI — e.g. Ulusal Staj Programı (ulusalstajprogrami.iskur.gov.tr, opens ~January, e-Devlet login).
- Dedupe across sources: merge duplicates into one listing keeping a list of all source URLs. Dedupe key = URL + normalized company+title+location (`dedupe_key` has a UNIQUE index; empty URLs are exempt). Keep `first_seen` (drives "new since last run"); mark listings no longer found as `expired`, **never delete**.

### Listing fields (schema in `db.py`)

title, company, location, sources (list), source_urls (list), url, apply_url, posted_date, deadline, employment_type, description, contact_email, contact_phone, company_url, dedupe_key, first_seen, last_seen, status (new / saved / applied / interview / rejected / ignored / expired), notes, starred; plus `kind` (`listing` | `page_change`).

Scrape status lives in `scrape_runs` / `scrape_sources` / `scrape_logs` (per-source status, counts, errors, log lines).

### UI views (all implemented in M1)

- Listings: filter by source, city, keyword, status, "new only", starred; sortable (links preserve filters); card list on mobile; "page changed" entries labeled; CSV export of the current filtered view.
- Detail: full description, contact fields with copy buttons, "open original" link, status dropdown, notes box.
- Scrape: last successful scrape time, per-source toggles (read-only until M2), run history with per-source rows + error logs. "Şimdi tara" is disabled until M2.
- Settings: read-only effective config (write-back not implemented yet).
- Defaults — keywords: "makine mühendisliği stajı", "mechanical engineering intern", "staj", "otomotiv staj", "üretim mühendisliği staj", "tasarım mühendisliği staj". Cities: İstanbul, Kocaeli, Bursa, İzmir, Sakarya, Ankara.

## Testing

- `tests/` uses a per-test temp DB (`conftest.py` wipes `INTERNHUNT_*` env vars, so tests never see your real environment).
- Future adapter tests must use **saved HTML fixtures** (no live requests) so selector breakage is detected without hitting sites — parsing, Cloudflare email decoding, dedupe.

## Milestones (stop after each, let the user review)

1. ✅ **Done**: DB layer (WAL, full schema), FastAPI app + OpenAPI, responsive UI with demo data, config handling, tests, PowerShell run instructions.
2. Scraper CLI + Youthall adapter end to end; web "Scrape now" launches the CLI subprocess.
3. kariyer.net adapter.
4. LinkedIn adapter (public pages + add-by-URL fallback).
5. Anbean, Kampüsüm (email decoding), Eleman.net adapters + cross-source merging.
6. Youthside (Anadolu Isuzu first) + page watcher with seeded company list.
7. Polish: dedupe tuning, "new since last run" highlighting, startup catch-up, auth, PWA, reminders, Task Scheduler script, Containerfile, README (Windows local run, Task Scheduler, container, VPS behind Caddy/HTTPS, Tailscale option).
8. Optional: push notifications (ntfy or Telegram bot) after each scheduled run.

## README sections to write (milestone 7)

Local run on Windows (PowerShell) → Task Scheduler setup → container run → VPS Linux deployment behind reverse proxy with HTTPS (Caddy) → keeping it private via Tailscale instead of public exposure.
