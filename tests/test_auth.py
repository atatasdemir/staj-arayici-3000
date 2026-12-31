"""The pieces behind the password gate: bind-address check, Basic header parsing,
the middleware on its own. The app-level behaviour (every route behind the
password, `serve --host`) is in test_app.py.
"""

from __future__ import annotations

import base64

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from internhunt.security import (
    BasicAuthMiddleware,
    basic_password,
    check_bind_address,
    is_exempt,
    is_loopback_host,
)


def _b64(raw: str | bytes) -> str:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    return base64.b64encode(data).decode("ascii")


# ------------------------------------------------------------- bind address


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.0.0.2", "localhost", "LOCALHOST", "::1", "[::1]", " 127.0.0.1 "]
)
def test_loopback_hosts(host):
    assert is_loopback_host(host)


@pytest.mark.parametrize(
    "host",
    [
        "0.0.0.0",
        "::",
        "192.168.1.5",
        "10.0.0.1",
        "100.112.134.37",  # a Tailscale address is reachable by every peer
        "example.com",
        "localhost.example.com",
        "0",
        "",
        None,
    ],
)
def test_other_hosts_are_not_loopback(host):
    assert not is_loopback_host(host)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_loopback_without_a_password_may_start(host):
    check_bind_address(host, None)  # does not raise


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com", "", None])
def test_other_hosts_without_a_password_refuse_to_start(host):
    with pytest.raises(SystemExit, match="INTERNHUNT_AUTH_PASSWORD"):
        check_bind_address(host, None)


def test_an_empty_password_is_no_password():
    with pytest.raises(SystemExit):
        check_bind_address("0.0.0.0", "")


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "127.0.0.1"])
def test_any_host_with_a_password_may_start(host):
    check_bind_address(host, "s3cret")  # does not raise


# ---------------------------------------------------------- header parsing


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Basic " + _b64("user:pw"), "pw"),
        ("basic " + _b64("user:pw"), "pw"),  # the scheme is case-insensitive
        ("BASIC " + _b64("user:pw"), "pw"),
        ("Basic   " + _b64("user:pw") + "  ", "pw"),
        ("Basic " + _b64(":pw"), "pw"),  # empty username
        ("Basic " + _b64("user:"), ""),  # empty password parses; it just never matches
        ("Basic " + _b64("user:p:w"), "p:w"),  # only the first colon separates
        ("Basic " + _b64("ş:şifre"), "şifre"),
    ],
)
def test_basic_password_parses_credentials(header, expected):
    assert basic_password(header) == expected


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Basic",
        "Basic ",
        "Bearer " + _b64("user:pw"),
        "Basic !!!",
        "Basic " + _b64("nocolon"),
        "Basic " + _b64(b"\xff\xfe:\xfd"),  # not UTF-8
        _b64("user:pw"),  # no scheme
    ],
)
def test_basic_password_rejects_malformed_headers(header):
    assert basic_password(header) is None


# ------------------------------------------------------------ exempt paths


@pytest.mark.parametrize(
    "path",
    ["/static/app.css", "/static/icons/icon-192x192.png", "/static/", "/sw.js", "/manifest.webmanifest"],
)
def test_public_paths(path):
    assert is_exempt(path)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/listings",
        "/api/health",
        "/api/listings/export",
        "/docs",
        "/openapi.json",
        "/static",  # no trailing slash: that is a redirect to the mount, not a file
        "/staticfiles/x.css",
        "/Static/app.css",
        "/sw.js/",
        "/sw.json",
        "/manifest.json",
        "/api/static/app.css",
    ],
)
def test_everything_else_is_protected(path):
    assert not is_exempt(path)


# --------------------------------------------------------------- middleware


def _gated_app(password: str = "s3cret") -> Starlette:
    async def page(request):
        return PlainTextResponse("private")

    async def socket(websocket):
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    app = Starlette(
        routes=[
            Route("/page", page),
            Route("/api/thing", page),
            Route("/sw.js", page),
            WebSocketRoute("/ws", socket),
        ]
    )
    app.add_middleware(BasicAuthMiddleware, password=password)
    return app


def test_middleware_needs_a_password():
    with pytest.raises(ValueError):
        BasicAuthMiddleware(Starlette(), password="")


def test_middleware_challenges_and_lets_the_right_password_through():
    client = TestClient(_gated_app())
    denied = client.get("/page")
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"] == 'Basic realm="InternHunt", charset="UTF-8"'
    assert "private" not in denied.text
    assert client.get("/page", headers={"Authorization": "Basic " + _b64("u:s3cret")}).text == "private"
    assert client.get("/page", headers={"Authorization": "Basic " + _b64("u:nope")}).status_code == 401


def test_middleware_401_body_depends_on_the_path():
    client = TestClient(_gated_app())
    assert client.get("/api/thing").json() == {"detail": "Not authenticated"}
    assert "Authentication required" in client.get("/page").text


def test_middleware_serves_public_paths_without_credentials():
    assert TestClient(_gated_app()).get("/sw.js").text == "private"


def test_middleware_gates_websockets_too():
    client = TestClient(_gated_app())
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/ws"):
            pass
    assert refused.value.code == 1008

    with client.websocket_connect("/ws", headers={"Authorization": "Basic " + _b64("u:s3cret")}) as ws:
        assert ws.receive_text() == "hello"
