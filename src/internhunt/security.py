"""Single-user password gate and the bind-address guard.

The password is `Config.auth_password`, which `load_config()` reads from the
INTERNHUNT_AUTH_PASSWORD environment variable only (config.yaml is never
consulted, so the secret cannot end up in a committed file).

With a password set, `BasicAuthMiddleware` puts HTTP Basic Auth in front of the
whole app: UI pages, `/api/*`, `/docs`, `/openapi.json` - and unknown paths too,
so a 401 never reveals whether a URL exists. Any username is accepted; only the
password is checked.

Open access (no password) is only allowed on a loopback address:
`check_bind_address()` refuses to build an app that would listen anywhere else.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import secrets

from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

# The only paths served without credentials. None of them carries personal data
# (vendored CSS/JS and icons, the service worker script, the PWA manifest), and
# browsers fetch the manifest and its icons *without* credentials, so protecting
# them would make the app impossible to install while a password is set.
EXEMPT_PATHS: frozenset[str] = frozenset({"/sw.js", "/manifest.webmanifest"})
EXEMPT_PREFIXES: tuple[str, ...] = ("/static/",)

CHALLENGE = 'Basic realm="InternHunt", charset="UTF-8"'


def is_exempt(path: str) -> bool:
    """Whether a request path is served without the password."""
    return path in EXEMPT_PATHS or path.startswith(EXEMPT_PREFIXES)


# ------------------------------------------------------------- bind address


def is_loopback_host(host: str | None) -> bool:
    """True for `localhost` and loopback IPs (127.0.0.0/8, ::1).

    Everything else - 0.0.0.0, ::, LAN addresses, other hostnames, an empty
    host - counts as reachable from other machines.
    """
    name = (host or "").strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def check_bind_address(host: str | None, password: str | None) -> None:
    """Refuse (SystemExit) to serve beyond this machine without a password.

    `host` must be the address the server will really bind: the `--host` flag
    when given, otherwise the configured host.
    """
    if password or is_loopback_host(host):
        return
    raise SystemExit(
        f"Refusing to start: {host or '(empty host)'!r} is not a loopback address "
        "and no password is set, so anyone who can reach it could read and change "
        "your listings and notes. Set the INTERNHUNT_AUTH_PASSWORD environment "
        "variable (it is read from the environment only, not from config.yaml), "
        "or bind to 127.0.0.1."
    )


# ----------------------------------------------------------- HTTP Basic Auth


def basic_password(header: str | None) -> str | None:
    """The password from an `Authorization: Basic ...` header; None when absent or malformed."""
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except ValueError:  # bad base64 (binascii.Error) or not UTF-8 (UnicodeDecodeError)
        return None
    _username, colon, password = decoded.partition(":")
    return password if colon else None


def _digest(password: str) -> bytes:
    # Compare fixed-length digests: compare_digest then leaks neither the
    # password's length nor (for str arguments) chokes on non-ASCII characters.
    return hashlib.sha256(password.encode("utf-8")).digest()


class BasicAuthMiddleware:
    """Pure-ASGI HTTP Basic Auth in front of an app, for one shared password."""

    def __init__(self, app: ASGIApp, password: str) -> None:
        if not password:
            raise ValueError("BasicAuthMiddleware needs a non-empty password")
        self.app = app
        self._expected = _digest(password)

    def _authorized(self, scope: Scope) -> bool:
        supplied = basic_password(Headers(scope=scope).get("authorization"))
        return supplied is not None and secrets.compare_digest(
            _digest(supplied), self._expected
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Lifespan has no path and nothing to protect. WebSockets are gated too, so a
        # route added later cannot slip past the password.
        if (
            scope["type"] not in ("http", "websocket")
            or is_exempt(scope["path"])
            or self._authorized(scope)
        ):
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await WebSocketClose(code=1008)(scope, receive, send)
            return
        headers = {"WWW-Authenticate": CHALLENGE}
        if scope["path"].startswith("/api/"):
            response = JSONResponse(
                {"detail": "Not authenticated"}, status_code=401, headers=headers
            )
        else:
            response = PlainTextResponse(
                "Giriş gerekli / Authentication required", status_code=401, headers=headers
            )
        await response(scope, receive, send)
