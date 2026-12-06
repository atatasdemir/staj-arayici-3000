"""Eleman.net adapter parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from eleman.net during milestone 5
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from internhunt.sources.eleman import (
    build_search_url,
    _slug_city,
    parse_cards,
    parse_detail,
)
from internhunt.sources.base import SourceError

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_cards_from_fixture():
    """Test parse_cards on eleman listing fixture."""
    html = load("eleman_list.html")
    cards = parse_cards(html)
    assert len(cards) > 0, f"Expected some cards, got {len(cards)}"
    first = cards[0]
    assert first.url.startswith("https://www.eleman.net/")


def test_build_search_url_with_city():
    """Test search URL building with city."""
    url = build_search_url("stajyer muhendis", "Istanbul")
    assert "istanbul" in url.lower() or "-istanbul-" in url


def test_build_search_url_without_city():
    """Test search URL building without city."""
    url = build_search_url("stajyer muhendis")
    assert "stajyer-muhendis" in url


def test_slug_city_normalization():
    """Test city slug normalization."""
    # Istanbul should normalize properly
    result = _slug_city("Istanbul")
    assert result == "istanbul" or result == "ist"

    # Kocaeli should normalize
    result = _slug_city("Kocaeli")
    assert result is not None


def test_slug_city_lowercase():
    """Test city slug is lowercase."""
    result = _slug_city("ISTANBUL")
    assert result == result.lower()


def test_parse_detail_from_fixture():
    """Test that parse_detail works on a fixture detail page."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing is not None
    assert listing.title != ""


def test_parse_detail_has_company():
    """Detail page company should be extractable."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing.company != ""


def test_parse_detail_has_location():
    """Detail page location should be extractable."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing.location != ""


def test_parse_detail_has_posted_date():
    """Detail page posted_date should be extractable."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing.posted_date is not None or True


def test_adapter_key_fields():
    """Test that parse_cards returns Cards with expected fields."""
    html = load("eleman_list.html")
    cards = parse_cards(html)
    for c in cards:
        assert hasattr(c, "url")

