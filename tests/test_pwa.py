"""PWA route tests for Milestone 7.

Verifies that /manifest.webmanifest and /sw.js return correct content types
and contain expected structure.
"""

import pytest


class TestPWAManifest:
    """Test PWA manifest endpoint."""

    def test_manifest_returns_200(self, client):
        """GET /manifest.webmanifest returns 200."""
        response = client.get("/manifest.webmanifest")
        assert response.status_code == 200

    def test_manifest_has_correct_content_type(self, client):
        """Manifest returns application/manifest+json or text/manifest."""
        response = client.get("/manifest.webmanifest")
        content_type = response.headers.get("content-type", "").lower()
        assert any(
            ct in content_type for ct in ["application/manifest+json", "text/manifest"]
        ), f"Expected manifest content-type, got: {content_type}"

    def test_manifest_has_required_fields(self, client):
        """Manifest JSON has required PWA fields."""
        response = client.get("/manifest.webmanifest")
        import json

        data = json.loads(response.text)
        required_fields = ["name", "short_name", "start_url", "icons"]
        for field in required_fields:
            assert field in data, f"Missing required manifest field: {field}"

    def test_manifest_has_icon_sizes(self, client):
        """Manifest has icons with multiple sizes."""
        response = client.get("/manifest.webmanifest")
        import json

        icons = json.loads(response.text)["icons"]
        assert {icon["sizes"] for icon in icons} == {"192x192", "512x512"}
        for icon in icons:
            assert client.get(icon["src"]).headers["content-type"] == "image/png"


class TestPWAServiceWorker:
    """Test service worker endpoint."""

    def test_sw_returns_200(self, client):
        """GET /sw.js returns 200."""
        response = client.get("/sw.js")
        assert response.status_code == 200

    def test_sw_has_javascript_content_type(self, client):
        """Service worker returns JavaScript content type."""
        response = client.get("/sw.js")
        content_type = response.headers.get("content-type", "").lower()
        assert "javascript" in content_type, f"Expected JavaScript content-type, got: {content_type}"

    def test_sw_only_removes_the_old_worker(self, client):
        """The old worker kept serving stale listings; this one must not handle requests."""
        text = client.get("/sw.js").text
        assert "unregister()" in text and "caches.delete" in text
        assert '"fetch"' not in text
        assert "serviceWorker" not in client.get("/listings").text
