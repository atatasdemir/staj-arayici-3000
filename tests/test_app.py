"""App routes: server-rendered UI, JSON API, OpenAPI surface, CSV export."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest

from internhunt.config import default_config
from internhunt.app import create_app
from internhunt.formatting import format_description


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
    assert client.get("/api/listings/1").json()["status"] == "applied"


def test_status_form_rejects_unknown_status(client):
    response = client.post("/listings/1/status", data={"status": "bogus"})
    assert response.status_code == 422


def test_notes_form_saves_notes(client):
    response = client.post(
        "/listings/1/notes", data={"notes": "ARA — referans var"}
    )
    assert response.status_code == 200
    assert client.get("/api/listings/1").json()["notes"] == "ARA — referans var"


def test_star_toggle_from_list(client):
    before = client.get("/api/listings/1").json()["starred"]
    response = client.post(
        "/listings/1/star",
        headers={"HX-Request": "true", "HX-Target": "listing-list"},
    )
    assert response.status_code == 200
    assert 'class="cards"' in response.text  # list partial, not the page shell
    after = client.get("/api/listings/1").json()["starred"]
    assert after is (not before)


def test_star_toggle_from_detail(client):
    response = client.post(
        "/listings/1/star",
        headers={"HX-Request": "true", "HX-Target": "detail-content"},
    )
    assert response.status_code == 200
    assert 'id="detail-content"' in response.text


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


# ------------------------------------------------------------------ JSON API


def test_api_listings_returns_all_fields(client):
    response = client.get("/api/listings")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] >= 10
    item = data["items"][0]
    for field in (
        "id", "kind", "title", "company", "location", "sources", "source_urls",
        "url", "apply_url", "posted_date", "deadline", "employment_type",
        "description", "contact_email", "contact_phone", "company_url",
        "first_seen", "last_seen", "status", "notes", "starred",
    ):
        assert field in item


def test_api_listings_filters(client):
    by_source = client.get("/api/listings", params={"source": "youthall"}).json()
    assert by_source["total"] >= 1
    assert all("youthall" in item["sources"] for item in by_source["items"])

    by_city = client.get("/api/listings", params={"city": "Ankara"}).json()
    assert by_city["total"] >= 1
    assert all("Ankara" in item["location"] for item in by_city["items"])

    new_only = client.get("/api/listings", params={"new_only": "true"}).json()
    assert all(item["status"] == "new" for item in new_only["items"])


def test_api_listing_detail_and_404(client):
    item = client.get("/api/listings/1").json()
    assert item["title"]
    assert client.get("/api/listings/99999").status_code == 404


def test_api_patch_updates_and_signals_htmx(client):
    response = client.patch("/api/listings/1", json={"status": "interview"})
    assert response.status_code == 200
    assert response.json()["status"] == "interview"
    assert response.headers["HX-Trigger"] == "listingsChanged"
    assert client.get("/api/listings/1").json()["status"] == "interview"


def test_api_patch_validation_and_404(client):
    assert client.patch("/api/listings/1", json={"status": "bogus"}).status_code == 422
    assert client.patch("/api/listings/99999", json={"status": "new"}).status_code == 404


def test_api_scrape_runs(client):
    runs = client.get("/api/scrape/runs").json()
    assert len(runs) == 2
    assert runs[0]["id"] in (1, 2)
    detail = client.get(f"/api/scrape/runs/{runs[0]['id']}")
    assert detail.status_code == 200
    assert "sources" in detail.json() and "logs" in detail.json()
    assert client.get("/api/scrape/runs/99999").status_code == 404


def test_api_scrape_start_requires_enabled_source(client, config):
    # config fixture has default sources with some enabled (youthside, pagewatcher);
    # therefore the scrape proceeds and creates a run. Returns 202 Accepted.
    before = {run["id"] for run in client.get("/api/scrape/runs").json()}
    response = client.post("/api/scrape")
    assert response.status_code == 202
    after = {run["id"] for run in client.get("/api/scrape/runs").json()}
    # With default config having youthside+pagewatcher enabled, a run is created.
    assert len(after) > len(before)  # at least one new run was spawned

def test_api_scrape_start_spawns_subprocess(config, monkeypatch):
    """POST /api/scrape creates a run row and launches the CLI (never in-process)."""
    from fastapi.testclient import TestClient

    from internhunt.app import create_app

    cfg = replace(config, sources={"youthall": True})
    spawned: list[tuple[int, str]] = []

    def fake_spawn(run_id: int, triggered_by: str = "manual") -> int:
        spawned.append((run_id, triggered_by))
        return os.getpid()

    monkeypatch.setattr("internhunt.scrape.spawn_scrape_process", fake_spawn)

    with TestClient(create_app(cfg)) as scrape_client:
        response = scrape_client.post("/api/scrape")
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "running"
        run_id = data["run_id"]
        assert spawned == [(run_id, "manual")]

        run = scrape_client.get(f"/api/scrape/runs/{run_id}").json()
        assert run["status"] == "running"
        assert any(f"pid {os.getpid()}" in log["message"] for log in run["logs"])

        # A second start while one is running -> 409 with the active run id.
        again = scrape_client.post("/api/scrape")
        assert again.status_code == 409
        assert again.json()["detail"]["run_id"] == run_id
        assert spawned == [(run_id, "manual")]  # no second subprocess


def test_scrape_ui_button_spawns_and_panel_polls(config, monkeypatch):
    """'Scrape now' returns the panel in running state with 3s HTMX polling."""
    from fastapi.testclient import TestClient

    from internhunt.app import create_app

    cfg = replace(config, sources={"youthall": True})
    monkeypatch.setattr(
        "internhunt.scrape.spawn_scrape_process",
        lambda run_id, triggered_by="manual": os.getpid(),
    )

    with TestClient(create_app(cfg)) as scrape_client:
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


def test_api_scrape_start_spawn_failure_is_500(config, monkeypatch):
    from fastapi.testclient import TestClient

    from internhunt.app import create_app

    cfg = replace(config, sources={"youthall": True})

    def boom(run_id: int, triggered_by: str = "manual") -> int:
        raise OSError("cannot fork")

    monkeypatch.setattr("internhunt.scrape.spawn_scrape_process", boom)

    with TestClient(create_app(cfg)) as scrape_client:
        response = scrape_client.post("/api/scrape")
        assert response.status_code == 500
        assert "cannot fork" in response.json()["detail"]
        # The run row must not stay 'running' forever.
        runs = scrape_client.get("/api/scrape/runs").json()
        assert runs[0]["status"] == "failed"


def test_api_config_redacts_password():
    # Test that auth password is redacted from config API when configured
    from fastapi.testclient import TestClient

    cfg = replace(
        default_config(),
        auth_password="s3cret",
    )
    app = create_app(cfg)
    client = TestClient(app)
    response = client.get("/api/config")
    assert response.status_code == 200
    data = response.json()
    assert data["auth_configured"] is True
    assert "s3cret" not in response.text
    assert data["catch_up_hours"] == 20


def test_api_health(client):
    data = client.get("/api/health").json()
    assert data["status"] == "ok"
    assert data["listings"] >= 10


def test_openapi_documents_everything(client):
    spec = client.get("/openapi.json").json()
    for path in (
        "/api/listings",
        "/api/listings/export",
        "/api/listings/{listing_id}",
        "/api/scrape/runs",
        "/api/scrape/runs/{run_id}",
        "/api/scrape",
        "/api/config",
        "/api/health",
    ):
        assert path in spec["paths"], f"missing {path}"
    assert "patch" in spec["paths"]["/api/listings/{listing_id}"]
    assert spec["info"]["title"] == "InternHunt API"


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


def test_api_clear_scrape_logs(client):
    # The fixture seeds demo data with 2 runs
    db = client.app.state.db
    initial_runs = len(db.list_scrape_runs())
    assert initial_runs == 2  # from seed_demo

    response = client.post("/api/scrape/logs/clear")
    assert response.status_code == 200
    data = response.json()
    assert data["deleted"] == 2
    assert data["keep"] == 0

    # Verify runs were deleted
    remaining = db.list_scrape_runs()
    assert len(remaining) == 0


def test_api_clear_scrape_logs_keep_latest(client):
    db = client.app.state.db
    # Seed adds 2 runs; add 1 more
    db.insert_scrape_run("manual", "success", "2026-01-03T00:00:00+00:00")
    assert len(db.list_scrape_runs()) == 3

    response = client.post("/api/scrape/logs/clear?keep=2")
    assert response.status_code == 200
    data = response.json()
    assert data["deleted"] == 1
    assert data["keep"] == 2

    remaining = db.list_scrape_runs()
    assert len(remaining) == 2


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
    assert "Henüz çalışma yok" in response.text  # runs cleared
    remaining = db.list_scrape_runs()
    assert len(remaining) == 0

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
    ids = ["detail-title", "meta-title", "notes-title", "description-title"]
    positions = [text.index(f'id="{i}"') for i in ids]
    assert positions == sorted(positions)


@pytest.mark.parametrize("path", ["/listings", "/listings/1", "/scrape", "/settings"])
def test_reminder_banner_is_gone(config, path):
    from fastapi.testclient import TestClient

    cfg = replace(
        config,
        reminders=[{"name": "İŞKUR Gençlik Programı", "url": "https://www.iskur.gov.tr"}],
    )
    with TestClient(create_app(cfg)) as c:
        response = c.get(path)
    assert response.status_code == 200
    assert "İŞKUR Gençlik Programı" not in response.text
    assert "iskur.gov.tr" not in response.text
    assert "dismiss-reminders" not in response.text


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
