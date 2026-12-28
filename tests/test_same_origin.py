"""Other web pages must not reach the app through the user's browser."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from internhunt.app import create_app

HOME = "http://127.0.0.1:8000"


@pytest.fixture
def local(app):
    with TestClient(app, base_url=HOME) as client:
        yield client


@pytest.mark.parametrize("origin", ["http://evil.test", "null", "http://127.0.0.1:9000", "http://[x"])
def test_change_from_another_page_is_refused(local, origin):
    response = local.post("/listings/1/notes", data={"notes": "x"}, headers={"Origin": origin})
    assert response.status_code == 403
    assert local.get("/api/listings/1").json()["notes"] != "x"


@pytest.mark.parametrize("headers", [{}, {"Origin": HOME}])
def test_own_pages_and_scripts_can_change_data(local, headers):
    assert local.post("/listings/1/notes", data={"notes": "x"}, headers=headers).status_code == 200


def test_reading_with_a_foreign_origin_is_left_to_the_browser(local):
    assert local.get("/listings", headers={"Origin": "http://evil.test"}).status_code == 200


@pytest.mark.parametrize("host", ["evil.test", "evil.test:8000", "192.168.1.5:8000"])
def test_without_a_password_only_this_computer_is_served(local, host):
    response = local.get("/api/listings", headers={"Host": host})
    assert response.status_code == 403
    assert "INTERNHUNT_AUTH_PASSWORD" in response.json()["detail"]


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1", "[::1]:8000"])
def test_loopback_names_are_served(local, host):
    assert local.get("/api/listings", headers={"Host": host}).status_code == 200


def test_with_a_password_any_name_works_but_foreign_changes_do_not(config):
    app = create_app(replace(config, auth_password="s"))
    with TestClient(app, base_url="https://staj.example") as client:
        client.auth = ("", "s")
        assert client.get("/api/listings").status_code == 200
        form = {"data": {"notes": "x"}}
        assert client.post("/listings/1/notes", **form).status_code == 200
        foreign = client.post("/listings/1/notes", headers={"Origin": "https://evil.test"}, **form)
        assert foreign.status_code == 403
