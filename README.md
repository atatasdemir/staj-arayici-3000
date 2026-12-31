# InternHunt — Kişisel Staj Takip Aracı

Personal internship finder for a mechanical engineering student in Turkey.
Server-rendered web UI + JSON API, SQLite backend, multi-source scraping.

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

## 📦 Quick Start (Windows, PowerShell)

```powershell
# 1. Install dependencies
uv sync

# 2. Start the web UI (default: 127.0.0.1:8000); the first start creates an empty database
uv run python -m internhunt serve
```

Open `http://127.0.0.1:8000/listings` in your browser.

---

## 🪟 Windows Local Run & Task Scheduler

### Run locally

```powershell
uv run python -m internhunt serve
```

The app binds to `127.0.0.1:8000` by default. Open http://127.0.0.1:8000/listings in your browser.

### Daily scrape with Windows Task Scheduler

```powershell
.\scripts\register_task.ps1                      # from this checkout: uv run python -m internhunt scrape
.\scripts\register_task.ps1 -RunTime 07:30       # another time of day
.\scripts\register_task.ps1 -ExePath C:\Tools\InternHunt\internhunt.exe   # the portable build instead
.\scripts\register_task.ps1 -Unregister          # remove the task again
```

No administrator prompt is needed: the task is registered for your own account and runs while you are logged on. It is named **InternHunt-Scrape** (`-TaskName` changes that; registering again replaces it) and:

- runs daily at 09:00 (`-RunTime`);
- if the PC was off at that time, runs as soon as possible afterwards (`StartWhenAvailable`);
- never starts a second copy while one is still running, and also runs on battery;
- runs `uv run python -m internhunt scrape` in the project folder, or `internhunt.exe scrape` in the exe's folder (so it uses that folder's `config.yaml` and `data\`), both with `--triggered-by scheduled`;
- logs progress to the SQLite DB (viewable in the UI under *Tarama → Tarihçe*, where these runs show as `scheduled`).

Scheduling from the checkout needs `uv` on `PATH`.

To manually trigger a scrape from the UI, click **Şimdi tara** on the *Tarama* page. This spawns the CLI subprocess and shows live progress.

---

## 💾 Portable `.exe` (Windows)

Download `internhunt.exe` from the [latest release](https://github.com/atatasdemir/staj-arayici-3000/releases/latest). It runs without Python or uv installed.

To publish a new one, raise the version and get that change onto `main`. GitHub Actions builds the `.exe` on Windows, checks that it starts and adds it to a new release:

```powershell
uv version --bump minor    # 0.2.0 -> 0.3.0, in pyproject.toml and uv.lock
```

Or build it yourself:

```powershell
.\scripts\build_exe.ps1

# or directly:
uv run --group build pyinstaller internhunt.spec --noconfirm --clean
```

The result is `dist\internhunt.exe`. Copy it into any folder you can write to and double-click it: it starts the server and opens the UI in your browser. Close the console window to stop it.

On first run it creates `config.yaml` (from `config.example.yaml`) and `data\internhunt.db` next to the `.exe`. Most sources are off in that file; **copy your own `config.yaml` next to the `.exe` before the first start** to keep your cities and sources. Do it again when a new version adds sources: *Tarama* and *Ayarlar* name the ones your file does not have.

### Using the `.exe` and the project folder side by side

Each copy has its own database next to it, so notes, stars and applications made in one do not appear in the other. To share one, write the same full path into the `config.yaml` of the `.exe` (forward slashes):

```yaml
db_path: C:/path/to/staj-arayici-3000/data/internhunt.db
```

- Listings, notes and stars already in the other database are not carried over, so check it before you switch.
- Keep both copies on the same version, and run one at a time. The footer of every page shows the version and the database in use; a second copy refuses to start while the first one uses the port.
- Pointing `INTERNHUNT_CONFIG` at the project's `config.yaml` is not enough: a relative `db_path` still means the folder of the `.exe`.

```powershell
.\internhunt.exe                      # web UI + open the browser
.\internhunt.exe --no-browser         # web UI only
.\internhunt.exe serve --port 9000    # web UI on another port
.\internhunt.exe scrape               # one scrape run, no UI
```

To scrape daily without opening the UI, schedule it: `.\scripts\register_task.ps1 -ExePath <folder>\internhunt.exe` (see above).

---

## 📱 Android (Termux)

The app also runs on a phone in Termux: start it with `python -m internhunt serve` and open http://127.0.0.1:8000 in the phone's browser.

- The phone has its own `config.yaml` and its own database. Nothing is synchronized with the PC.
- `max_workers: 1` in `config.yaml` scrapes one source after another, which needs less memory.
- `uv sync` may fail there: `uv.lock` has no ready-made Android build of `pydantic-core` or `pyyaml`, so they have to be compiled.

---

## 🔒 Tailscale Private Network

To open the app from another device, use Tailscale instead of exposing it to the internet.

### Run with Tailscale

```powershell
tailscale up

# Then run the app binding to the Tailscale IP. That is not a loopback address,
# so a password is required (see Password protection):
$env:INTERNHUNT_AUTH_PASSWORD = "choose-a-long-password"
uv run python -m internhunt serve --host 100.112.134.37
```

Your Tailscale IP (e.g. `100.112.134.37`) becomes the access URL:
`http://100.112.134.37:8000/listings`

---

## 🛠 Configuration

All configuration is in `config.yaml` (committed defaults, no secrets) or via `INTERNHUNT_*` environment variables. See `src/internhunt/config.py` for the full list.

### Key settings

| Setting               | Description                                                  | Default |
|----------------------|--------------------------------------------------------------|---------|
| `catch_up_hours`     | On startup, auto‑trigger scrape if the last run (complete or partial) finished > N hours ago | `20`    |
| `INTERNHUNT_AUTH_PASSWORD` | Password for single‑user auth (environment variable only, not a `config.yaml` key) | none |
| `host`               | Bind address (`127.0.0.1` = local only)                      | `127.0.0.1` |
| `port`               | TCP port                                                     | `8000`  |
| `keywords`           | Search keywords (JSON array or `;`‑separated)                  | 7: makine mühendisliği stajı, stajyer, ... |
| `cities`             | Target cities (JSON array or `;`‑separated)                  | İstanbul, Kocaeli, Bursa, İzmir, Sakarya, Ankara; this repo's `config.yaml` has İstanbul and Kocaeli |
| `sources.*`          | Per‑source enable/disable; `config.example.yaml` says why most are off by default | see config.yaml |
| `linkedin.*`         | LinkedIn pacing: searches per run, pause between them, hours off after a 429, posting age in days | `2`, `30`-`60` s, `12`, `14` |
| `kariyernet.*`       | Kariyer.net pacing: searches per run, hours off after a refusal (HTTP 403), days until an unseen listing closes | `6`, `20`, `30` |
| `linkedin.searches`, `kariyernet.searches` | The searches of that source, keywords listed under each city; used instead of `keywords` and `cities` | see config.yaml |
| `max_workers`        | Sources scraped in parallel; `1` = one after another (env: `INTERNHUNT_MAX_WORKERS`) | `4` |

A misspelled setting is ignored and named in a warning at startup and on *Tarama* and *Ayarlar*. A value of the wrong kind stops the app with the name of the setting.

### Environment-variable precedence

`built-in defaults` → `config.yaml` → `INTERNHUNT_*` env vars

### Password protection

Set `INTERNHUNT_AUTH_PASSWORD` and the whole app, UI and JSON API, sits behind HTTP Basic Auth:

```powershell
$env:INTERNHUNT_AUTH_PASSWORD = "choose-a-long-password"
uv run python -m internhunt serve

curl.exe -u ":choose-a-long-password" http://127.0.0.1:8000/api/config   # API clients
```

- **Browsers** show their own login prompt. Type any username and the password (only the password is checked).
- **Everything needs the password**, including `/docs`, `/openapi.json` and URLs that do not exist (a 401 never reveals which pages exist). The only exceptions are `/static/*`, `/sw.js` and `/manifest.webmanifest`: vendored CSS/JS, icons, `sw.js` and the PWA manifest hold no personal data, and browsers fetch the manifest without credentials, so protecting it would stop the app from being installed.
- Basic Auth sends the password with every request, so use it over HTTPS or Tailscale, not plain HTTP across the internet. There is no logout (close the browser) and no lockout after failed attempts.
- With no password the app is open, which is only allowed on a loopback address. The check uses the address that will really be bound, so `serve --host 0.0.0.0` refuses to start without a password even when `config.yaml` says `127.0.0.1`.
- Without a password on `127.0.0.1` / `localhost` / `::1` the app runs open, but only answers requests addressed to one of those names. Behind a reverse proxy with a public name it answers 403 until a password is set.
- With or without a password, changes requested by other websites through your browser are refused.

---

## 🧪 Test Suite

```powershell
uv run pytest -q        # full suite
uv run pytest tests/test_db.py -q    # DB schema tests
uv run pytest tests/test_app.py -q   # UI + API tests
```

The tests use in‑process `httpx.MockTransport` fixtures — no live network required.

---

## 📬 Contact & Ethics

- This tool is for **personal use only**.
- Check each source's `robots.txt` and Terms of Service before enabling its adapter.
- Adapters that ship **disabled** have terms or robots.txt rules against scraping, or terms that could not be verified; `config.example.yaml` lists which.
- Politeness: randomized delays, normal browser UA, `Accept-Language: tr-TR`, retries with exponential backoff, capped at 60s.

---

## ❤️ Acknowledgements

- Built with Python 3.12, FastAPI, SQLite, HTMX, Pico.css.
- Source adapters: Youthall, Kariyer.net, LinkedIn, Anbean, Kampüsüm, Eleman.net, Youthside, Koç Kariyerim, Hirex, TUSAŞ, HRPeak, Baykar, page watcher.
- Test fixtures stored in `tests/fixtures/`.
- Scheduling helper: Windows Task Scheduler (PowerShell).
