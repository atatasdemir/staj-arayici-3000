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

### Auto-start with Windows Task Scheduler

Use the included PowerShell script to register a scheduled task:

```powershell
# From an elevated PowerShell prompt:
.\scripts\register_task.ps1 -RunTime 09:00
```

This creates a task named **InternHunt-Scrape** that:

- Runs daily at 09:00 (configurable)
- If the computer was off at 09:00, runs as soon as it's turned on (`StartWhenAvailable`)
- Executes `python -m internhunt scrape` inside the `.venv` environment
- Logs progress to the SQLite DB (viewable in the UI under *Tarama → Tarihçe*)

**Task Scheduler details**

| Field               | Value                |
|--------------------|----------------------|
| Task name          | `InternHunt-Scrape`  |
| Action             | `python -m internhunt scrape` |
| Trigger            | Daily at 09:00       |
| Options            | `StartWhenAvailable`, keep history |

To manually trigger a scrape from the UI, click **Şimdi tara** on the *Tarama* page. This spawns the CLI subprocess and shows live progress.

---

## 💾 Portable `.exe` (Windows)

Build a single `internhunt.exe` that runs without Python or uv installed:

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

The container uses the same `uv`-based entrypoint as the local run. Volume‑mount `config.yaml` to override defaults (keywords, cities, auth_password, etc.).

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

   # Create config from template
   cp config.yaml config.local.yaml
   # Edit config.local.yaml:
   #   - Set auth_password if you want single‑user password protection
   #   - Set keywords/cities for your target positions
   #   - Set host=0.0.0.0 so Caddy can reach it

   # Start the server
   uv run python -m internhunt serve --host 0.0.0.0
   ```

2. **Bind to `0.0.0.0`** if you want Caddy to proxy to it, **or** keep `127.0.0.1` and use Tailscale (see below).

3. **Enable auto‑start** with the systemd timer/service files included in `deploy/`.

4. **HTTPS via Caddy** — Caddy will automatically provision a Let's Encrypt certificate for `internhunt.your-domain.com`.

### Important: Auth required for non‑local bind

If you set `host` to anything other than `127.0.0.1` (or `localhost`/`::1`), the app will **refuse to start** unless `INTERNHUNT_AUTH_PASSWORD` is configured. Set the env var or add `auth_password` to `config.yaml` to allow open access on a non‑local address.

---

## 🔒 Tailscale Private Network

Instead of exposing the app publicly, you can run it behind Tailscale for a private secure network.

### Run with Tailscale

```powershell
# On the VPS or Windows machine:
tailscale up --advertise-tags=tag:internhunt

# Then run the app binding to the Tailscale IP:
uv run python -m internhunt serve --host 127.0.0.1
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
| `catch_up_hours`     | On startup, auto‑trigger scrape if last success > N hours ago | `20`    |
| `auth_password`      | Password for single‑user auth (env: `INTERNHUNT_AUTH_PASSWORD`) | `None`  |
| `host`               | Bind address (`127.0.0.1` = local only)                      | `127.0.0.1` |
| `port`               | TCP port                                                     | `8000`  |
| `keywords`           | Search keywords (JSON array or `;`‑separated)                  | 6 makine mühendisliği stajı etc. |
| `cities`             | Target cities (JSON array or `;`‑separated)                  | 6 İstanbul, Kocaeli, Bursa, İzmir, Sakarya, Ankara |
| `sources.*`          | Per‑source enable/disable (youthall, kariyernet, linkedin disabled by ToS) | see config.yaml |
| `max_workers`        | Sources scraped in parallel; `1` = one after another (env: `INTERNHUNT_MAX_WORKERS`) | `4` |
| `reminders`          | Reminder entries (not currently shown in the UI)                       | 1 reminder |

### Environment-variable precedence

`built-in defaults` → `config.yaml` → `INTERNHUNT_*` env vars

### Auth enforcement

- If `host` is `127.0.0.1` / `localhost` / `::1`: auth is **optional** (app runs open).
- If `host` is non‑local and `INTERNHUNT_AUTH_PASSWORD` is **not set**: app exits immediately on startup with an error message.
- If `host` is non‑local and `INTERNHUNT_AUTH_PASSWORD` **is set**: a cookie‑based login screen appears at `/login`, and API endpoints return `401` when not authenticated.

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