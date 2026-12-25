# InternHunt — Kişel Staj Takip Aracı

Personal internship finder for a mechanical engineering student in Turkey.
Server-rendered web UI + JSON API, SQLite backend, multi-source scraping.

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

## 📦 Quick Start (Windows, PowerShell)

```powershell
# 1. Install dependencies
uv sync

# 2. Create and initialize the database (first run)
uv run python -m internhunt seed-demo

# 3. Start the web UI (default: 127.0.0.1:8000)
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
uv version --bump minor    # 0.1.0 -> 0.2.0, in pyproject.toml and uv.lock
```

Or build it yourself:

```powershell
.\scripts\build_exe.ps1

# or directly:
uv run --group build pyinstaller internhunt.spec --noconfirm --clean
```

The result is `dist\internhunt.exe`. Copy it into any folder you can write to and double-click it: it starts the server and opens the UI in your browser. Close the console window to stop it.

On first run it creates `config.yaml` (from `config.example.yaml`) and `data\internhunt.db` next to the `.exe`. To bring over an existing setup, copy your `config.yaml` and `data\` folder next to it.

```powershell
.\internhunt.exe                      # web UI + open the browser
.\internhunt.exe --no-browser         # web UI only
.\internhunt.exe serve --port 9000    # web UI on another port
.\internhunt.exe scrape               # one scrape run, no UI
```

To scrape daily without opening the UI, schedule it: `.\scripts\register_task.ps1 -ExePath <folder>\internhunt.exe` (see above).

---

## 🐳 Container / Podman & Docker

### Docker run

```powershell
docker run -d \
  --name internhunt \
  -v "$(pwd)/data:/app/data" \
  -v "$(pwd)/config.yaml:/app/config.yaml:ro" \
  -p 8000:8000 \
  internhunt:latest
```

### Podman run

```powershell
podman run -d \
  --name internhunt \
  -v "$(pwd)/data:/app/data" \
  -v "$(pwd)/config.yaml:/app/config.yaml:ro" \
  -p 8000:8000 \
  internhunt:latest
```

The container uses the same `uv`-based entrypoint as the local run. Volume‑mount `config.yaml` to override defaults (keywords, cities, etc.). A container has to listen on `0.0.0.0` to be reachable, so it also needs `-e INTERNHUNT_HOST=0.0.0.0 -e INTERNHUNT_AUTH_PASSWORD=...`: without the password it refuses to start (see *Password protection* below).

---

## 🌐 VPS Linux Deployment Behind Caddy/HTTPS

### Caddyfile example

```caddy
internhunt.your-domain.com {
  reverse_proxy 127.0.0.1:8000
  header X-Content-Type-Options "nosniff"
  header X-Frame-Options "DENY"
}
```

### Setup steps

1. **Install the app on the VPS**

   ```powershell
   # Clone the repo
   git clone https://github.com/your-user/staj-arayici-3000.git
   cd staj-arayici-3000

   # Install deps
   uv sync

   # The password is required because the server will listen beyond localhost.
   # It is read from the environment only, never from config.yaml.
   $env:INTERNHUNT_AUTH_PASSWORD = "choose-a-long-password"

   # Optional: your own copy of the config (keywords, cities, sources)
   cp config.yaml config.local.yaml
   $env:INTERNHUNT_CONFIG = "config.local.yaml"

   # Start the server. Caddy on the same machine reaches 127.0.0.1:8000, so that is enough;
   # add --host 0.0.0.0 only if the proxy runs on another machine.
   uv run python -m internhunt serve
   ```

2. **Keep `127.0.0.1`** when Caddy runs on the same machine (listening on `0.0.0.0` would also expose port 8000 without HTTPS), or use Tailscale (see below).

3. **Enable auto‑start** with the systemd timer/service files included in `deploy/`.

4. **HTTPS via Caddy** — Caddy will automatically provision a Let's Encrypt certificate for `internhunt.your-domain.com`.

### Important: always set a password on a VPS

If the address it will listen on is anything other than `127.0.0.1` / `localhost` / `::1` (whether from `host` in `config.yaml`, `INTERNHUNT_HOST`, or `serve --host`), the app **refuses to start** unless `INTERNHUNT_AUTH_PASSWORD` is set.

That check cannot protect you behind a reverse proxy: with the app on `127.0.0.1` it has no way to know that Caddy is public, so it starts without a password and anyone who reaches Caddy can read and change your listings and notes. Set the password there too. See *Password protection* below.

---

## 🔒 Tailscale Private Network

Instead of exposing the app publicly, you can run it behind Tailscale for a private secure network.

### Run with Tailscale

```powershell
# On the VPS or Windows machine:
tailscale up --advertise-tags=tag:internhunt

# Then run the app binding to the Tailscale IP. That is not a loopback address,
# so a password is required (see Password protection):
$env:INTERNHUNT_AUTH_PASSWORD = "choose-a-long-password"
uv run python -m internhunt serve --host 100.112.134.37
```

Your Tailscale IP (e.g. `100.112.134.37`) becomes the access URL:
`http://100.112.134.37:8000/listings`

### Task Scheduler with Tailscale

The Windows PowerShell script registers the task to run locally; the scrape results are stored in the shared SQLite file, accessible from any Tailscale peer.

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
| `keywords`           | Search keywords (JSON array or `;`‑separated)                  | 6 makine mühendisliği stajı etc. |
| `cities`             | Target cities (JSON array or `;`‑separated)                  | 6 İstanbul, Kocaeli, Bursa, İzmir, Sakarya, Ankara |
| `sources.*`          | Per‑source enable/disable (youthall, kariyernet, linkedin disabled by ToS) | see config.yaml |
| `linkedin.*`         | LinkedIn pacing: searches per run, pause between them, hours off after a 429, posting age in days | `2`, `30`-`60` s, `12`, `14` |
| `kariyernet.*`       | Kariyer.net pacing: searches per run, hours off after a refusal (HTTP 403), days until an unseen listing closes | `6`, `20`, `30` |
| `max_workers`        | Sources scraped in parallel; `1` = one after another (env: `INTERNHUNT_MAX_WORKERS`) | `4` |
| `reminders`          | Reminder entries (not currently shown in the UI)                       | 1 reminder |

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
- **Everything needs the password**, including `/docs`, `/openapi.json` and URLs that do not exist (a 401 never reveals which pages exist). The only exceptions are `/static/*`, `/sw.js` and `/manifest.webmanifest`: vendored CSS/JS, icons, the service worker and the PWA manifest hold no personal data, and browsers fetch the manifest without credentials, so protecting it would stop the app from being installed.
- Basic Auth sends the password with every request, so use it over HTTPS (Caddy) or Tailscale, not plain HTTP across the internet. There is no logout (close the browser) and no lockout after failed attempts.
- With no password the app is open, which is only allowed on a loopback address. The check uses the address that will really be bound, so `serve --host 0.0.0.0` refuses to start without a password even when `config.yaml` says `127.0.0.1`.
- Without a password but on `127.0.0.1` / `localhost` / `::1`: nothing changes, the app runs open.

---

## 🧪 Test Suite

```powershell
uv run pytest -q        # full suite (162+ tests)
uv run pytest tests/test_db.py -q    # DB schema tests
uv run pytest tests/test_app.py -q   # UI + API tests
```

All 162+ tests use in‑process `httpx.MockTransport` fixtures — no live network required.

---

## 📬 Contact & Ethics

- This tool is for **personal use only**.
- Check each source's `robots.txt` and Terms of Service before enabling its adapter.
- Adapters that ship **disabled** (`youthall`, `kariyernet`, `linkedin`) have use‑agreement or robots.txt restrictions; enable only if you have permission.
- Politeness: randomized delays, normal browser UA, `Accept-Language: tr-TR`, retries with exponential backoff, capped at 60s.

---

## ❤️ Acknowledgements

- Built with Python 3.12, FastAPI, SQLite, HTMX, Pico.css.
- Source adapters: youthall, kariyer.net, LinkedIn, anbean, kampusum, eleman.net, youthside, pagewatcher.
- Test fixtures stored in `tests/fixtures/`.
- Scheduling helpers: Windows Task Scheduler (PowerShell), systemd (Linux), cron.