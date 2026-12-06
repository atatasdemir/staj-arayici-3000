"""Auth enforcement tests for Milestone 7.

Tests: non-local bind without password refuses to start,
local bind without password allows open access,
password-protected endpoints, login/logout session flow.
"""

import pytest
from dataclasses import replace
from fastapi.testclient import TestClient
from internhunt.config import load_config
from internhunt.security import check_bind_address, is_enabled, password_matches


class TestAuthEnforcement:
    """Test auth binding enforcement via check_bind_address logic."""

    def test_non_local_bind_without_password_refuses(self):
        """check_bind_address raises SystemExit for non-local host without password."""
        # Non-local host without password should raise SystemExit
        with pytest.raises(SystemExit):
            check_bind_address("0.0.0.0")

    def test_local_bind_without_password_allowed(self):
        """check_bind_address allows local host without password."""
        # Local host should NOT raise SystemExit
        try:
            check_bind_address("127.0.0.1")
        except SystemExit:
            pytest.fail("Local host should not raise SystemExit")

    def test_non_local_bind_with_password_allowed(self):
        """check_bind_address allows non-local host with password configured."""
        import internhunt.security as sec
        sec._PASSWORD = "s3cret"

        # Non-local host with password should NOT raise SystemExit
        try:
            check_bind_address("0.0.0.0")
        except SystemExit:
            pytest.fail("Non-local host with password should not raise SystemExit")


class TestLoginLogoutFlow:
    """Test login/logout session flow."""

    def test_logout_clears_cookie(self, monkeypatch):
        """Logout clears the session cookie."""
        from internhunt.app import create_app
        from internhunt.config import load_config

        cfg = load_config()
        cfg = replace(cfg, auth_password="s3cret")

        app = create_app(cfg)
        client = TestClient(app)

        # First, login
        client.post("/login", data={"password": "s3cret"})

        # Check cookie exists
        assert client.cookies.get("session_token") is not None

        # Logout
        response = client.get("/logout", follow_redirects=False)

        # Cookie should be cleared
        assert client.cookies.get("session_token") is None

    def test_login_wrong_password_fails(self, monkeypatch):
        """Login with wrong password fails."""
        from internhunt.app import create_app
        from internhunt.config import load_config

        cfg = load_config()
        cfg = replace(cfg, auth_password="s3cret")

        app = create_app(cfg)
        client = TestClient(app)

        response = client.post("/login", data={"password": "wrong"}, follow_redirects=False)
        # Should not be logged in
        assert client.cookies.get("session_token") is None

        # Should get error response
        assert response.status_code in (302, 200, 401)


class TestPasswordAuth:
    """Test password-protected API endpoints."""

    def test_auth_login_works(self, monkeypatch):
        """Login with correct password sets session cookie."""
        from internhunt.app import create_app
        from internhunt.config import load_config

        cfg = load_config()
        cfg = replace(cfg, auth_password="s3cret")

        app = create_app(cfg)
        client = TestClient(app)

        # POST login with correct password
        response = client.post(
            "/login",
            data={"password": "s3cret"},
            follow_redirects=False,
        )
        # Should get a 302 redirect or 200 with set cookie
        assert response.status_code in (302, 200)

        # Check that a cookie was set
        cookies = client.cookies.get("session_token")
        assert cookies is not None, "No session cookie set after login"

    def test_login_wrong_password_fails(self, monkeypatch):
        """Login with wrong password fails."""
        from internhunt.app import create_app
        from internhunt.config import load_config

        cfg = load_config()
        cfg = replace(cfg, auth_password="s3cret")

        app = create_app(cfg)
        client = TestClient(app)

        response = client.post("/login", data={"password": "wrong"}, follow_redirects=False)
        # Should not be logged in
        assert client.cookies.get("session_token") is None

        # Should get error response
        assert response.status_code in (302, 200, 401)