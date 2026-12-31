# InternHunt — Kişisel Staj Takip Aracı

Personal internship finder for a mechanical engineering student in Turkey.
Server-rendered web UI, SQLite backend, multi-source scraping.

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

## 📦 Quick Start (Windows)

You need [git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/) once. Then get the project folder, in PowerShell:

```powershell
git clone https://github.com/atatasdemir/staj-arayici-3000.git
```

**Double-click `InternHunt.cmd` in that folder.** It downloads the newest version, starts the app and opens it in your browser. Close its window to stop the app.

- For an icon on the desktop: right-click `InternHunt.cmd`, *Send to*, *Desktop (create shortcut)*.
- Without internet it says **NOT UPDATED** and starts the version you have.
- If InternHunt is already running from this folder, only its page opens, without an update.
- The database is `data\internhunt.db` in this folder. The first start creates it empty.

**NOT UPDATED because of your own changes?** Git names the file, usually `config.yaml`. It is never overwritten. To get the update and keep your changes, run this in the project folder:

```powershell
git stash
git pull
git stash pop
```

### Run it from PowerShell instead

```powershell
uv run python -m internhunt serve
```

The app binds to `127.0.0.1:8000` by default. Open http://127.0.0.1:8000/listings in your browser. `serve --open` does that for you.

### Daily scrape with Windows Task Scheduler

```powershell
.\scripts\register_task.ps1                      # every day at 09:00
.\scripts\register_task.ps1 -RunTime 07:30       # another time of day
.\scripts\register_task.ps1 -Unregister          # remove the task again
```

No administrator prompt is needed: the task is registered for your own account and runs while you are logged on. It is named **InternHunt-Scrape** (`-TaskName` changes that; registering again replaces it) and:

- runs daily at 09:00 (`-RunTime`);
- if the PC was off at that time, runs as soon as possible afterwards (`StartWhenAvailable`);
- never starts a second copy while one is still running, and also runs on battery;
- runs `uv run python -m internhunt scrape` in the project folder, with `--triggered-by scheduled`;
- logs progress to the SQLite DB (viewable in the UI under *Tarama → Tarihçe*, where these runs show as `scheduled`).

It needs `uv` on `PATH`, and scans with the version in the folder: only `InternHunt.cmd` downloads updates.

To manually trigger a scrape from the UI, click **Şimdi tara** on the *Tarama* page. This spawns the CLI subprocess and shows live progress.

---

### Coming from `internhunt.exe`

There are no new `.exe` versions. If you used one, it had its own database, so look for notes and applications there first: `data\internhunt.db` next to the `.exe`. To use that database from now on, close both apps, rename the project folder's `data` folder to `data-old`, and copy the whole `data` folder of the `.exe` in its place. The two databases are not merged. If you scheduled the `.exe` with Task Scheduler, run `.\scripts\register_task.ps1` once: it replaces that task.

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
| `sources.*`          | Per‑source enable/disable; `src/internhunt/sources/NOTES.md` says why most are off by default | see config.yaml |
| `linkedin.*`         | LinkedIn pacing: searches per run, pause between them, hours off after a 429, posting age in days | `2`, `30`-`60` s, `12`, `14` |
| `kariyernet.*`       | Kariyer.net pacing: searches per run, hours off after a refusal (HTTP 403), days until an unseen listing closes | `6`, `20`, `30` |
| `linkedin.searches`, `kariyernet.searches` | The searches of that source, keywords listed under each city; used instead of `keywords` and `cities` | see config.yaml |
| `max_workers`        | Sources scraped in parallel; `1` = one after another (env: `INTERNHUNT_MAX_WORKERS`) | `4` |

A misspelled setting is ignored and named in a warning at startup and on *Tarama* and *Ayarlar*. A value of the wrong kind stops the app with the name of the setting.

### Environment-variable precedence

`built-in defaults` → `config.yaml` → `INTERNHUNT_*` env vars

### Password protection

Set `INTERNHUNT_AUTH_PASSWORD` and the whole app sits behind HTTP Basic Auth:

```powershell
$env:INTERNHUNT_AUTH_PASSWORD = "choose-a-long-password"
uv run python -m internhunt serve
```

- **Browsers** show their own login prompt. Type any username and the password (only the password is checked).
- **Everything needs the password**, including the CSV export and URLs that do not exist (a 401 never reveals which pages exist). The only exceptions are `/static/*`, `/sw.js` and `/manifest.webmanifest`: vendored CSS/JS, icons, `sw.js` and the PWA manifest hold no personal data, and browsers fetch the manifest without credentials, so protecting it would stop the app from being installed.
- Basic Auth sends the password with every request, so use it over HTTPS or Tailscale, not plain HTTP across the internet. There is no logout (close the browser) and no lockout after failed attempts.
- With no password the app is open, which is only allowed on a loopback address. The check uses the address that will really be bound, so `serve --host 0.0.0.0` refuses to start without a password even when `config.yaml` says `127.0.0.1`.
- Without a password on `127.0.0.1` / `localhost` / `::1` the app runs open, but only answers requests addressed to one of those names. Behind a reverse proxy with a public name it answers 403 until a password is set.
- With or without a password, changes requested by other websites through your browser are refused.

---

## 🧪 Test Suite

```powershell
uv run pytest -q        # full suite
uv run pytest tests/test_db.py -q    # DB schema tests
uv run pytest tests/test_app.py -q   # UI tests
```

The tests use in‑process `httpx.MockTransport` fixtures — no live network required.

---

## 📬 Contact & Ethics

- This tool is for **personal use only**.
- Check each source's `robots.txt` and Terms of Service before enabling its adapter.
- Adapters that ship **disabled** have terms or robots.txt rules against scraping, or terms that could not be verified; `src/internhunt/sources/NOTES.md` lists which.
- Politeness: randomized delays, normal browser UA, `Accept-Language: tr-TR`, retries with exponential backoff, capped at 60s.

---

## ❤️ Acknowledgements

- Built with Python 3.12, FastAPI, SQLite, HTMX, Pico.css.
- Source adapters: Youthall, Kariyer.net, LinkedIn, Anbean, Kampüsüm, Eleman.net, Youthside, Koç Kariyerim, Hirex, TUSAŞ, HRPeak, Baykar, page watcher.
- Test fixtures stored in `tests/fixtures/`.
- Scheduling helper: Windows Task Scheduler (PowerShell).
