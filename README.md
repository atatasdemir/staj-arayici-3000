# InternHunt

A personal internship finder for a mechanical engineering student in Turkey. It collects listings from job boards and company career pages, hides the irrelevant ones, and keeps track of what you saved and applied to. Everything runs on your own computer.

## Start (Windows)

Install [git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/) once, then download the project:

```powershell
git clone https://github.com/atatasdemir/staj-arayici-3000.git
```

Double-click **`InternHunt.cmd`** in that folder. It gets the newest version, starts the app and opens it in your browser. Close its window to stop the app.

If it says **NOT UPDATED**, you are offline or have changed a file yourself, usually `config.yaml`. The app still starts with the version you have. To update and keep your changes, run `git stash`, `git pull`, `git stash pop` in the folder.

Your listings and notes are in `data\internhunt.db`.

**Used the old `internhunt.exe`?** It has its own database, in the `data` folder next to it. To keep using that one, close both apps, rename this folder's `data` to `data-old` and copy the old `data` here.

## Scan for listings

Click **Şimdi tara** on the *Tarama* page, or let Windows scan every day at 09:00:

```powershell
.\scripts\register_task.ps1                  # -RunTime 07:30 for another time
.\scripts\register_task.ps1 -Unregister      # stop the daily scan
```

## Settings

Keywords, cities, sources and scan limits are in `config.yaml`, with comments explaining each one.

Some sites restrict scraping. [Source notes](src/internhunt/sources/NOTES.md) lists what is known about each. This tool is for personal use only.

## Use it from another device

Only this computer can open the app by default. To reach it from your phone, use [Tailscale](https://tailscale.com/) and set a password:

```powershell
$env:INTERNHUNT_AUTH_PASSWORD = "choose-a-long-password"
uv run python -m internhunt serve --host <your-tailscale-ip>
```

Then open `http://<your-tailscale-ip>:8000` and log in with any username and that password. Set a password behind a reverse proxy too, and don't use plain HTTP over the internet.

The app can also run on the phone itself, in Termux, with its own separate database.

## Development

```powershell
uv run python -m internhunt serve    # start without updating
uv run pytest -q                     # run the tests, no internet needed
```

Built with Python 3.12, FastAPI, SQLite and HTMX. [AGENTS.md](AGENTS.md) has the technical details.
