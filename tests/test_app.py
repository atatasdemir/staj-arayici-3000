"""App routes: server-rendered UI, health check, CSV export."""

from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import os
import re
import sys
from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from internhunt.__main__ import main
from internhunt.config import default_config
from internhunt.app import create_app
from internhunt.db import utcnow
from internhunt.formatting import format_description
from internhunt.security import is_exempt


# ----------------------------------------------------------------- UI pages


def test_root_redirects_to_listings(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/listings"


def test_listings_page_renders_demo_cards(client):
    response = client.get("/listings")
    assert response.status_code == 200
    assert "Makine Mühendisliği Stajyeri" in response.text
    assert 'id="filters"' in response.text
    assert 'hx-get="/listings"' in response.text  # HTMX filter wiring
    assert "badge-watch" in response.text  # page-change entry is labeled


def test_listings_htmx_partial_has_no_page_shell(client):
    response = client.get("/listings", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "<html" not in response.text
    assert 'class="cards"' in response.text


def test_listings_status_filter(client):
    response = client.get("/listings?status=new", headers={"HX-Request": "true"})
    assert response.status_code == 200
    # "Otomasyon Stajyeri" is seeded as expired.
    assert "Otomasyon Stajyeri" not in response.text


def test_detail_page_and_partial(client):
    response = client.get("/listings/1")
    assert response.status_code == 200
    assert 'id="detail-content"' in response.text
    assert "Açıklama" in response.text
    assert "Notu kaydet" in response.text

    partial = client.get("/listings/1", headers={"HX-Request": "true"})
    assert partial.status_code == 200
    assert "<html" not in partial.text


def test_detail_missing_listing_is_404(client):
    assert client.get("/listings/99999").status_code == 404


def test_status_form_updates_listing(client):
    response = client.post(
        "/listings/1/status",
        data={"status": "applied"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert client.app.state.db.get_listing(1)["status"] == "applied"


def test_status_form_rejects_unknown_status(client):
    response = client.post("/listings/1/status", data={"status": "bogus"})
    assert response.status_code == 422


def test_notes_form_saves_notes(client):
    response = client.post(
        "/listings/1/notes", data={"notes": "ARA — referans var"}
    )
    assert response.status_code == 200
    assert client.app.state.db.get_listing(1)["notes"] == "ARA — referans var"


def _add_new(client, **fields) -> int:
    return client.app.state.db.insert_listing({"title": "Makine Stajyeri", "company": "C", **fields})


@pytest.mark.parametrize("was", ["new", "saved"])
def test_hiding_a_card_can_be_undone(client, was):
    listing_id = _add_new(client, status=was)
    status = lambda: client.app.state.db.get_listing(listing_id)["status"]  # noqa: E731
    form = {"q": "makine", "status": "", "source": ["youthall", ""]}  # the filter form comes along
    hidden = client.post(f"/listings/{listing_id}/hide", data=form, headers={"HX-Request": "true"}).text
    assert status() == "ignored"
    assert "<html" not in hidden and "“Makine Stajyeri” gizlendi" in hidden
    assert "Filtre: “makine”, Youthall" in hidden
    assert f'hx-vals=\'{{"was": "{was}"}}\'' in hidden

    back = client.post(f"/listings/{listing_id}/unhide", data={**form, "was": was}).text
    assert status() == was
    assert "gizlendi" not in back


def test_only_undecided_cards_can_be_hidden(client):
    applied = _add_new(client, status="applied")
    client.post(f"/listings/{applied}/hide")
    assert client.app.state.db.get_listing(applied)["status"] == "applied"
    client.post(f"/listings/{applied}/unhide", data={"was": "new"})
    assert client.app.state.db.get_listing(applied)["status"] == "applied"
    page = client.get("/listings").text
    assert f"/listings/{applied}/hide" not in page
    assert client.post("/listings/99999/hide").status_code == 404
    assert client.post("/listings/99999/unhide").status_code == 404


def test_hidden_cards_offer_to_come_back(client):
    hidden = _add_new(client, status="ignored")
    assert f"/listings/{hidden}/unhide" in client.get("/listings").text
    client.post(f"/listings/{hidden}/unhide", data={"was": "applied"})  # not a state it can come from
    assert client.app.state.db.get_listing(hidden)["status"] == "new"


def test_save_button_on_the_detail_page(client):
    listing_id = _add_new(client)
    assert 'hx-vals=\'{"status": "saved"}\'' in client.get(f"/listings/{listing_id}").text
    client.post(f"/listings/{listing_id}/status", data={"status": "saved"})
    text = client.get(f"/listings/{listing_id}").text
    assert "Kaydedildi ✓" in text and 'hx-vals=\'{"status": "new"}\'' in text


def test_no_countdown_once_applied(client):
    deadline = (date.today() + timedelta(days=2)).isoformat()
    open_id = _add_new(client, deadline=deadline)
    applied_id = _add_new(client, title="Üretim Stajyeri", deadline=deadline, status="applied")
    assert "2 gün kaldı" in client.get(f"/listings/{open_id}").text
    assert "2 gün kaldı" not in client.get(f"/listings/{applied_id}").text
    assert "2 gün kaldı" not in client.get("/listings", params={"q": "üretim", "status": "applied"}).text


def test_scrape_page_shows_history_and_errors(client):
    response = client.get("/scrape")
    assert response.status_code == 200
    assert "Son başarılı tarama" in response.text
    assert "HTTP 429" in response.text  # demo per-source error log
    assert "Şimdi tara" in response.text
    assert 'id="scrape-panel"' in response.text
    assert 'hx-post="/scrape"' in response.text  # wired to the CLI subprocess
    # No run is active: the panel must not poll.
    assert 'hx-trigger="every 3s"' not in response.text


def test_scrape_refresh_returns_panel_fragment(client):
    response = client.get("/scrape/refresh")
    assert response.status_code == 200
    assert "<html" not in response.text
    assert 'id="scrape-panel"' in response.text


def test_settings_page_shows_effective_config(client):
    response = client.get("/settings")
    assert response.status_code == 200
    assert "makine mühendisliği stajı" in response.text
    assert "data" in response.text  # db path
    assert "s3cret" not in response.text  # never rendered


def test_static_assets_are_served(client):
    for path in ("/static/htmx.min.js", "/static/pico.min.css", "/static/app.css"):
        assert client.get(path).status_code == 200


# ------------------------------------------------------- filters, health, export


def _exported(client, query: str = "") -> list[dict]:
    text = client.get(f"/api/listings/export?{query}").content.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def test_list_filters(client):
    everything = _exported(client, "show_irrelevant=true")
    wanted = {"youthall", "linkedin"}
    several = _exported(client, "show_irrelevant=true&source=youthall&source=linkedin")
    assert [row["id"] for row in several] == [
        row["id"] for row in everything if wanted & set(json.loads(row["sources"]))
    ]
    assert wanted <= {source for row in several for source in json.loads(row["sources"])}
    assert _exported(client, "show_irrelevant=true&source=") == everything

    in_ankara = _exported(client, "city=Ankara")
    assert in_ankara and all("Ankara" in row["location"] for row in in_ankara)


def test_listings_page_several_sources(client):
    page = client.get("/listings?source=youthall&source=linkedin&source=").text
    assert re.findall(r'name="source" value="(\w+)" checked', page) == ["youthall", "linkedin"]
    assert "Filtre: Youthall, LinkedIn" in page
    assert "source=youthall&amp;source=linkedin" in page  # CSV link keeps both

    # Hiding re-renders the list with the same sources.
    form = {"source": ["youthall", "linkedin"]}
    hidden = client.post("/listings/1/hide", data=form, headers={"HX-Request": "true"}).text
    assert "Filtre: Youthall, LinkedIn" in hidden


def test_scrape_button_starts_one_subprocess(config, monkeypatch):
    """"Şimdi tara" creates a run row and launches the CLI (never in-process)."""
    from fastapi.testclient import TestClient

    from internhunt.app import create_app

    cfg = replace(config, sources={"youthall": True})
    spawned: list[tuple[int, str]] = []

    def fake_spawn(run_id: int, triggered_by: str = "manual") -> int:
        spawned.append((run_id, triggered_by))
        return os.getpid()

    monkeypatch.setattr("internhunt.scrape.spawn_scrape_process", fake_spawn)

    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as scrape_client:
        db = scrape_client.app.state.db
        assert scrape_client.post("/scrape").status_code == 200
        run = db.get_running_run()
        assert spawned == [(run["id"], "manual")]
        logs = db.get_scrape_run(run["id"])["logs"]
        assert any(f"pid {os.getpid()}" in log["message"] for log in logs)

        # A second start while one is running is refused and names the active run.
        again = scrape_client.post("/scrape")
        assert again.status_code == 409
        assert f"#{run['id']}" in again.text
        assert spawned == [(run["id"], "manual")]  # no second subprocess


def test_scrape_ui_button_spawns_and_panel_polls(config, monkeypatch):
    """'Scrape now' returns the panel in running state with 3s HTMX polling."""
    from fastapi.testclient import TestClient

    from internhunt.app import create_app

    cfg = replace(config, sources={"youthall": True})
    monkeypatch.setattr(
        "internhunt.scrape.spawn_scrape_process",
        lambda run_id, triggered_by="manual": os.getpid(),
    )

    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as scrape_client:
        response = scrape_client.post(
            "/scrape", headers={"HX-Request": "true"}
        )
        assert response.status_code == 200
        assert 'id="scrape-panel"' in response.text
        assert 'hx-trigger="every 3s"' in response.text  # polling while running
        assert "badge-run-running" in response.text
        assert f"pid {os.getpid()}" in response.text

        # The refresh endpoint serves the same live panel.
        refresh = scrape_client.get("/scrape/refresh")
        assert refresh.status_code == 200
        assert 'hx-trigger="every 3s"' in refresh.text


def test_failed_scrape_start_is_explained(config, monkeypatch):
    from fastapi.testclient import TestClient

    from internhunt.app import create_app

    cfg = replace(config, sources={"youthall": True})

    def boom(run_id: int, triggered_by: str = "manual") -> int:
        raise OSError("cannot fork")

    monkeypatch.setattr("internhunt.scrape.spawn_scrape_process", boom)

    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as scrape_client:
        assert "cannot fork" in scrape_client.post("/scrape").text
        # The run row must not stay 'running' forever.
        assert scrape_client.app.state.db.list_scrape_runs()[0]["status"] == "failed"


def test_settings_page_never_shows_the_password():
    client = TestClient(
        create_app(replace(default_config(), auth_password="s3cret")), base_url="http://127.0.0.1"
    )
    response = client.get("/settings", auth=("anyone", "s3cret"))
    assert response.status_code == 200
    assert "s3cret" not in response.text


def test_api_health(client):
    data = client.get("/api/health").json()
    assert data["status"] == "ok"
    assert data["listings"] >= 10


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/api/listings", "/api/config"])
def test_there_is_no_json_api(client, path):
    assert client.get(path).status_code == 404


def test_csv_export_of_filtered_view(client):
    response = client.get("/api/listings/export", params={"status": "new"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel
    text = response.content.decode("utf-8-sig")
    lines = text.splitlines()
    assert lines[0].startswith("id,kind,title,company")
    assert len(lines) > 1
    assert all("expired" not in line for line in lines[1:])


def test_scrape_page_shows_clear_logs_button(client):
    response = client.get("/scrape")
    assert response.status_code == 200
    assert "Geçmişi temizle" in response.text
    assert 'hx-post="/scrape/logs/clear"' in response.text


def test_htmx_clear_logs_returns_panel(client):
    db = client.app.state.db
    db.insert_scrape_run("manual", "success", "2026-01-01T00:00:00+00:00")

    response = client.post(
        "/scrape/logs/clear",
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    # Returns the panel fragment (not full page)
    assert "scrape-panel" in response.text
    assert "2 çalışma silindi" in response.text
    assert len(db.list_scrape_runs()) == 1  # the last full run

# ------------------------------------------- description rendering and layout


def _set_listing_text(client, **fields):
    assignments = ", ".join(f"{name} = ?" for name in fields)
    with client.app.state.db.connection() as conn:
        conn.execute(
            f"UPDATE listings SET {assignments} WHERE id = 1", tuple(fields.values())
        )


def test_description_br_renders_as_markup_and_script_stays_escaped(client):
    _set_listing_text(
        client,
        description="Birinci<br>ikinci<br/>ucuncu<br />dorduncu\n\nYeni paragraf\n<script>alert(1)</script>",
    )
    text = client.get("/listings/1").text
    assert "<p>Birinci<br>ikinci<br>ucuncu<br>dorduncu</p>" in text
    assert "<p>Yeni paragraf<br>&lt;script&gt;alert(1)&lt;/script&gt;</p>" in text
    assert "&lt;br" not in text
    assert "<script>alert(1)</script>" not in text


@pytest.mark.parametrize(
    "raw",
    [
        "&lt;script&gt;alert(1)&lt;/script&gt;",
        "&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;",
        "&#60;img src=x onerror=alert(1)&#62;",
    ],
)
def test_format_description_escapes_entity_encoded_html(raw):
    rendered = str(format_description(raw))
    assert "<script" not in rendered
    assert "<img" not in rendered
    assert "&lt;" in rendered


def test_format_description_entities_bullets_and_headings():
    rendered = str(
        format_description("Ar-Ge &amp; Üretim\n**Gereksinimler**\n• bir\n- iki\n\n* üç\n-5 derece")
    )
    assert "<p>Ar-Ge &amp; Üretim</p>" in rendered
    assert "&amp;amp;" not in rendered
    assert "<h3>Gereksinimler</h3>" in rendered
    assert "<ul><li>bir</li><li>iki</li><li>üç</li></ul>" in rendered
    assert "<p>-5 derece</p>" in rendered


def test_format_description_links_urls():
    rendered = str(format_description("Bkz. (https://example.com/a?x=1&amp;y=2). Son"))
    assert (
        '(<a href="https://example.com/a?x=1&amp;y=2" target="_blank" rel="noopener">'
        "https://example.com/a?x=1&amp;y=2</a>). Son"
    ) in rendered


def test_format_description_url_cannot_break_out_of_href():
    rendered = str(format_description('https://example.com/"onmouseover="alert(1)'))
    assert 'href="https://example.com/"' in rendered
    assert '"onmouseover="' not in rendered
    assert "<a" not in str(format_description("javascript:alert(1)"))


def test_title_entities_are_unescaped_but_still_escaped_for_html(client):
    _set_listing_text(client, title="Johnson &amp; Johnson &lt;b&gt;Intern&lt;/b&gt;")
    for path in ("/listings", "/listings/1"):
        text = client.get(path).text
        assert "Johnson &amp; Johnson &lt;b&gt;Intern&lt;/b&gt;" in text
        assert "&amp;amp;" not in text
        assert "<b>Intern</b>" not in text


def test_detail_page_has_distinct_sections(client):
    text = client.get("/listings/1").text
    ids = ["detail-title", "description-title", "notes-title", "meta-title"]
    positions = [text.index(f'id="{i}"') for i in ids]
    assert positions == sorted(positions)


@pytest.mark.parametrize("path", ["/listings", "/listings/1", "/scrape", "/settings"])
def test_layout_renders_header_and_dark_mode_toggle(client, path):
    text = client.get(path).text
    head = text.split("</head>")[0]
    assert 'class="topbar"' in text
    assert 'id="theme-toggle"' in text
    assert 'localStorage.getItem("internhunt-theme")' in head
    assert 'localStorage.setItem("internhunt-theme"' in text
    assert "prefers-color-scheme: dark" in head
    # The theme must be applied before any stylesheet so there is no flash.
    assert head.index("data-theme") < head.index('rel="stylesheet"')


# ------------------------------------------------------------- password gate

PASSWORD = "s3cret"


def _basic(password: str, username: str = "anyone") -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
def secured_app(config):
    """The demo app with a password set, bound to loopback like the default."""
    return create_app(replace(config, auth_password=PASSWORD))


@pytest.fixture
def secured_client(secured_app):
    with TestClient(secured_app) as test_client:
        yield test_client


@pytest.fixture
def serve(monkeypatch, tmp_path):
    """Run `internhunt <args>` with uvicorn stubbed out.

    Calling it returns the (app, uvicorn kwargs) pairs uvicorn was asked to run.
    """
    settings = tmp_path / "cli-config.yaml"
    settings.write_text("port: 8123\n", encoding="utf-8")
    monkeypatch.setenv("INTERNHUNT_CONFIG", str(settings))
    monkeypatch.setenv("INTERNHUNT_DB_PATH", str(tmp_path / "cli.db"))
    started: list = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: started.append((app, kwargs)))

    def run(*args: str) -> list:
        monkeypatch.setattr(sys, "argv", ["internhunt", *args])
        main()
        return started

    run.started = started
    return run


# --- bind address: the safety check sees the host that will really be bound


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "intern.example.com"])
def test_serve_host_flag_on_a_non_loopback_address_needs_a_password(serve, host):
    # The configured host is the loopback default: only the flag points elsewhere.
    with pytest.raises(SystemExit) as refused:
        serve("serve", "--host", host)
    assert repr(host) in str(refused.value)
    assert "INTERNHUNT_AUTH_PASSWORD" in str(refused.value)
    assert serve.started == []  # uvicorn was never asked to listen


def test_serve_on_all_interfaces_with_a_password_starts_protected(serve, monkeypatch):
    monkeypatch.setenv("INTERNHUNT_AUTH_PASSWORD", PASSWORD)
    [(app, kwargs)] = serve("serve", "--host", "0.0.0.0")
    assert kwargs == {"host": "0.0.0.0", "port": 8123}
    assert app.state.config.host == "0.0.0.0"  # what Settings shows is what is bound
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/listings").status_code == 401
        assert client.get("/listings", auth=("anyone", PASSWORD)).status_code == 200


def test_serve_host_flag_overrides_a_non_loopback_configured_host(serve, monkeypatch):
    monkeypatch.setenv("INTERNHUNT_HOST", "0.0.0.0")
    with pytest.raises(SystemExit):
        serve("serve")  # configured host, no password
    assert serve.started == []

    [(app, kwargs)] = serve("serve", "--host", "127.0.0.1")  # the flag wins
    assert kwargs["host"] == "127.0.0.1"
    assert app.state.config.host == "127.0.0.1"


def test_refused_start_touches_nothing(config):
    """The check runs before the lifespan: no database, no catch-up scrape."""
    with pytest.raises(SystemExit):
        create_app(replace(config, host="0.0.0.0"))
    assert not config.db_path.exists()


# --- with a password: everything but the public files needs it


@pytest.mark.parametrize("path", ["/listings", "/api/health"])
def test_password_set_rejects_requests_without_credentials(secured_client, path):
    response = secured_client.get(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Basic ")
    # Only the challenge: neither page content nor configuration leaks.
    assert "Makine" not in response.text
    assert "db_path" not in response.text


@pytest.mark.parametrize("path", ["/listings", "/api/health"])
def test_password_set_accepts_valid_credentials(secured_client, path):
    assert secured_client.get(path, auth=("anyone", PASSWORD)).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param(_basic("wrong"), id="wrong-password"),
        pytest.param(_basic(""), id="empty-password"),
        pytest.param(_basic(PASSWORD + " "), id="trailing-space"),
        pytest.param(_basic(PASSWORD.upper()), id="wrong-case"),
        pytest.param({"Authorization": "Bearer " + PASSWORD}, id="wrong-scheme"),
        pytest.param({"Authorization": "Basic"}, id="no-token"),
        pytest.param({"Authorization": "Basic !!not-base64!!"}, id="bad-base64"),
        pytest.param(
            {"Authorization": "Basic " + base64.b64encode(PASSWORD.encode()).decode()},
            id="no-colon",
        ),
        pytest.param(
            {"Authorization": "Basic " + base64.b64encode(b"\xff\xfe:\xfd").decode()},
            id="not-utf8",
        ),
    ],
)
def test_password_set_rejects_bad_credentials(secured_client, headers):
    response = secured_client.get("/api/health", headers=headers)
    assert response.status_code == 401  # a 401, never a 500


def test_only_the_password_is_checked_not_the_username(secured_client):
    for username in ("anyone", "", "admin", "ata"):
        response = secured_client.get("/api/health", headers=_basic(PASSWORD, username))
        assert response.status_code == 200


def test_password_may_contain_colons_and_non_ascii_characters(config):
    password = "şifre:İğ:1"
    with TestClient(create_app(replace(config, auth_password=password))) as client:
        assert client.get("/api/health", headers=_basic(password)).status_code == 200
        assert client.get("/api/health", headers=_basic("şifre")).status_code == 401


def test_api_401_is_json_and_page_401_is_text(secured_client):
    api = secured_client.get("/api/health")
    assert api.headers["content-type"].startswith("application/json")
    assert api.json() == {"detail": "Not authenticated"}
    page = secured_client.get("/listings")
    assert page.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize(
    "path",
    ["/static/app.css", "/static/pico.min.css", "/static/htmx.min.js", "/sw.js", "/manifest.webmanifest"],
)
def test_static_files_service_worker_and_manifest_need_no_password(secured_client, path):
    # Browsers fetch the manifest without credentials; none of these hold personal data.
    assert secured_client.get(path).status_code == 200


def test_unknown_paths_do_not_reveal_whether_they_exist(secured_client):
    assert secured_client.get("/no/such/page").status_code == 401
    assert secured_client.get("/no/such/page", auth=("anyone", PASSWORD)).status_code == 404


def test_the_public_static_prefix_cannot_be_walked_out_of(secured_app):
    """httpx collapses `..` itself, so hand the raw path straight to the ASGI app."""

    async def status_of(path: str) -> int:
        sent: list[dict] = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await secured_app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "root_path": "",
                "headers": [],
                "client": ("127.0.0.1", 50000),
                "server": ("testserver", 80),
            },
            receive,
            send,
        )
        return next(m["status"] for m in sent if m["type"] == "http.response.start")

    for path in ("/static/../api/health", "/static/./../api/health", "/static/../listings"):
        assert asyncio.run(status_of(path)) == 404, path


def _every_route(app) -> set[tuple[str, str]]:
    """(method, path) of every route."""
    return {
        (method, route.path)
        for route in app.routes
        for method in getattr(route, "methods", None) or ()
        if method != "HEAD"
    }


def test_every_route_is_behind_the_password(secured_app):
    """Walks the real route table, so a route added later cannot skip the gate."""
    routes = {
        (method, re.sub(r"\{[^}]*\}", "1", path))
        for method, path in _every_route(secured_app)
        if not is_exempt(path)
    }
    # The walk must really cover the pages, their actions and /api, not an empty set.
    paths = {path for _, path in routes}
    assert {"/listings", "/listings/1/notes", "/scrape", "/api/health", "/api/listings/export"} <= paths
    assert len(routes) >= 15

    with TestClient(secured_app) as client:
        for method, path in sorted(routes):
            response = client.request(method, path)
            assert response.status_code == 401, f"{method} {path} is reachable without the password"


def test_unauthenticated_writes_are_rejected_and_change_nothing(secured_client):
    db = secured_client.app.state.db
    runs_before = len(db.list_scrape_runs())
    listing_before = db.get_listing(1)

    assert secured_client.post("/scrape").status_code == 401
    assert secured_client.post("/scrape/logs/clear").status_code == 401
    assert secured_client.post("/listings/1/status", data={"status": "applied"}).status_code == 401
    assert secured_client.post("/listings/1/notes", data={"notes": "x"}).status_code == 401

    assert len(db.list_scrape_runs()) == runs_before
    assert db.get_listing(1) == listing_before


def test_authenticated_writes_still_work(secured_client):
    auth = ("anyone", PASSWORD)
    form = secured_client.post(
        "/listings/1/notes", data={"notes": "ARA"}, headers={"HX-Request": "true"}, auth=auth
    )
    assert form.status_code == 200
    assert secured_client.app.state.db.get_listing(1)["notes"] == "ARA"


# --- no password on loopback: open, as before


@pytest.mark.parametrize("path", ["/listings", "/api/health"])
def test_no_password_on_loopback_stays_open(client, path):
    assert client.app.state.config.auth_password is None
    assert client.app.state.config.host == "127.0.0.1"
    assert client.get(path).status_code == 200


def test_no_password_ignores_a_credentials_header(client):
    assert client.get("/api/health", headers=_basic("whatever")).status_code == 200

def test_listings_responses_are_not_cached(client):
    # Page and fragment share a URL: a cached fragment would show up on Back.
    for headers in ({}, {"HX-Request": "true"}):
        response = client.get("/listings", headers=headers)
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["vary"] == "HX-Request"


def test_save_and_status_keep_the_note_being_typed(client):
    listing_id = _add_new(client)
    client.post(f"/listings/{listing_id}/status", data={"status": "saved", "notes": "tam not"})
    assert client.app.state.db.get_listing(listing_id)["notes"] == "tam not"
    client.post(f"/listings/{listing_id}/hide")  # no note box on a card
    client.post(f"/listings/{listing_id}/unhide", data={"was": "saved"})
    assert client.app.state.db.get_listing(listing_id)["notes"] == "tam not"
    assert client.get(f"/listings/{listing_id}").text.count('hx-include="[name=notes]"') == 2


def test_new_badge_is_left_out_where_the_section_says_it(client):
    _add_new(client, title="Makine Stajyeri Taze")
    _add_new(client, title="Makine Stajyeri Eski", first_seen="2026-01-01T00:00:00+00:00")
    text = client.get("/listings", params={"q": "makine stajyeri"}).text
    assert text.index("Yeni gelenler") < text.index("Makine Stajyeri Taze") < text.index("Makine Stajyeri Eski")
    assert "Yeni eklendi" not in text
    assert "1 Oca 2026 eklendi" in text


def test_scrape_button_shows_why_nothing_started(client, app):
    app.state.db.insert_scrape_run("manual", "running", utcnow())
    htmx = client.post("/scrape", headers={"HX-Request": "true"})
    assert (htmx.status_code, "Tarama zaten çalışıyor" in htmx.text) == (200, True)
    assert client.post("/scrape").status_code == 409


def test_scrape_is_not_started_with_a_broken_config(client, app, tmp_path, monkeypatch):
    broken = tmp_path / "broken.yaml"
    broken.write_text("port: abc\n", encoding="utf-8")
    monkeypatch.setenv("INTERNHUNT_CONFIG", str(broken))
    app.state.config.sources["youthside"] = True
    before = len(app.state.db.list_scrape_runs())
    assert "port must be a number" in client.post("/scrape", headers={"HX-Request": "true"}).text
    assert len(app.state.db.list_scrape_runs()) == before


def test_version_and_database_are_visible(client, app):
    health = client.get("/api/health").json()
    assert health["db_path"] == str(app.state.db.db_path)
    page = client.get("/settings").text
    assert health["version"] in page and health["db_path"] in page


def test_config_problems_are_shown_with_the_sources(config):
    cfg = replace(config, warnings=("config.yaml: x diye bir ayar yok",), unlisted_sources=("tusas",))
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as c:
        for path in ("/settings", "/scrape"):
            page = c.get(path).text
            assert "x diye bir ayar yok" in page and "<code>tusas</code>" in page


def test_settings_page_lists_a_sources_own_searches(config):
    cfg = replace(config, linkedin=replace(config.linkedin, searches=(("yaz stajı", "Kocaeli"),)))
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as c:
        page = c.get("/settings").text
    assert "LinkedIn aramaları" in page and "yaz stajı · Kocaeli" in page
    assert "Kariyer.net aramaları" not in page
