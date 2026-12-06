"""Simple single-user password auth for InternHut.

- Password is read from the env var ``INTERNHUNT_AUTH_PASSWORD`` (or
  ``auth_password`` in config.yaml).
- If the env var / config setting is set, every HTTP request to the API
  (``/api/*``) and the web UI must include a valid session cookie
  (``session_token``) or form field ``password``.
- A HMAC-signed cookie carries the username; the secret key is
  derived from the password so no separate secret file is needed.
- A hard startup guard: if the FastAPI app is told to bind to an address
  other than ``127.0.0.1`` / ``localhost`` / ``::1``, it will refuse to
  start unless ``auth_password`` is configured.
"""

import hashlib
import hmac
import time
from typing import Optional

from fastapi import Request
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Password / cookie helpers
# ---------------------------------------------------------------------------

_PASSWORD: Optional[str] = None
"""Password as read from env / config.  None means auth is off."""

_COOKIE_NAME = "session_token"
"""Cookie name that carries the signed identity."""


def _derive_key(password: str) -> bytes:
    """Derive a signing key from the user‑chosen password."""
    return hashlib.sha256(password.encode("utf-8")).digest()


def init(password: str) -> None:
    """Call once at startup to initialise the global password state."""
    global _PASSWORD
    _PASSWORD = password


def is_enabled() -> bool:
    """Return True when a password has been configured."""
    return _PASSWORD is not None


def password_matches(p: str) -> bool:
    """Compare a plain‑text password guess against the stored one."""
    return hmac.compare_digest(_derive_key(p), _derive_key(_PASSWORD))


def check_bind_address(host: str | None) -> None:
    """Refuse to start if binding to a non‑local address without auth.

    - Non‑local host + no password configured    -> SystemExit
    - Non‑local host + password configured        -> OK (auth enforced via middleware)
    - Local host (127.0.0.1/localhost/::1)       -> OK (auth optional)
    """
    host_clean = host.split(":")[0].lower() if host else ""
    loopbacks = {"127.0.0.1", "localhost", "::1"}
    is_loopback = host_clean in loopbacks
    auth_enabled = is_enabled()

    # If non‑local (not 127.0.0.1/localhost/::1) and no password configured
    # -> refuse to start
    if not is_loopback and not auth_enabled:
        raise SystemExit(
            "Refusing to start: binding to a non-local address requires "
            "password‑based authentication. Set INTERNHUNT_AUTH_PASSWORD "
            "or auth_password in config.yaml."
        )


def _make_cookie(username: str, max_age: int = 60 * 60 * 24 * 30) -> str:
    """Create a signed cookie value ``auth|timestamp``."""
    payload = f"auth|{int(time.time())}"
    sig = hmac.new(_derive_key(_PASSWORD), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}|{sig}"


def _verify_cookie(cookie_val: str) -> Optional[str]:
    """Verify a cookie value and return the username if valid, else None."""
    if not cookie_val:
        return None
    parts = cookie_val.split("|")
    if len(parts) != 3:
        return None
    auth_marker, timestamp_str, sig = parts
    if auth_marker != "auth":
        return None
    try:
        ts = int(timestamp_str)
    except ValueError:
        return None
    # Cookie expires after 30 days
    if time.time() - ts > 60 * 60 * 24 * 30:
        return None
    expected_sig = hmac.new(
        _derive_key(_PASSWORD), f"auth|{timestamp_str}".encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    return "authenticated_user"


def get_current_user(request: Request) -> Optional[str]:
    """Extract the authenticated username from request cookie or form data."""
    # 1) Check cookie first (works for any method)
    cookie = request.cookies.get(_COOKIE_NAME)
    user = _verify_cookie(cookie)
    if user:
        return user
    # 2) Check form field (for POST login only)
    if request.method == "POST":
        form = request.form
        form_password = form.get("password") if form else None
    else:
        form_password = None
    if form_password and password_matches(form_password):
        # login creates a cookie on the response; here we just return the name
        return form_password  # caller should set cookie via response
    return None


def login_response(response, username: str) -> None:
    """Set the authenticated cookie on the given response object."""
    response.set_cookie(
        key=_COOKIE_NAME,
        value=_make_cookie(username),
        httponly=True,
        samesite="Lax",
        max_age=60 * 60 * 24 * 30,
    )


def logout_response(response) -> None:
    """Clear the authenticated cookie."""
    response.delete_cookie(key=_COOKIE_NAME)


def get_current_user_dependency(request: Request) -> Optional[str]:
    """FastAPI dependency that returns the authenticated username or None."""
    return get_current_user(request)


# ---------------------------------------------------------------------------
# Convenience – quick test harness
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # Allow quick smoke‑test:  python -c "from internhunt.security import init, is_enabled, password_matches"
    pass