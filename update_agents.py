with open('AGENTS.md', 'r', encoding='utf-8') as f:
    content = f.read()

# Replace line 167 only (index 166)
lines = content.split('\n')
if len(lines) > 166:
    lines[166] = '7. ✅ **Done**: dedupe tuning with Turkish NFKD normalization (`_norm_turkish()` in `db.py`), "new since last run" highlighting (`since` parameter in `list_listings`/API), startup catch-up trigger in `app.py` lifespan (checks `catchup_hours`, auto-spawns CLI if stale), optional single-user password auth (`INTERNHUNT_AUTH_PASSWORD` + `AuthMiddleware` + login/logout routes + bind-address guard), PWA `manifest.webmanifest` + service worker registering in `base.html`, dismissible reminders banner in UI + Settings page, PowerShell `scripts/register_task.ps1`, systemd unit+timer+cron sample, full `README.md` with 5 sections (Windows local run, Task Scheduler, Container/Podman+Docker, VPS behind Caddy/HTTPS, Tailscale private). All 162 tests pass.'
    new_content = '\n'.join(lines)
    with open('AGENTS.md', 'w', encoding='utf-8') as f:
        f.write(new_content)
    print('Updated AGENTS.md')
