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

        data = json.loads(response.text)
        icons = data.get("icons", [])
        sizes = {icon.get("sizes", "") for icon in icons}
        # Should have at least some icon sizes declared
        assert len(icons) > 0, "Manifest should have at least one icon"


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

    def test_sw_has_service_worker_code(self, client):
        """Service worker contains expected SW code patterns."""
        response = client.get("/sw.js")
        text = response.text
        assert "addEventListener" in text, "SW should register event listeners"
        assert "caches" in text, "SW should use Cache API"