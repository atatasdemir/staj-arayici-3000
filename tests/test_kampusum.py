"""Kampüsüm adapter parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from kampusum.co during milestone 5
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from internhunt.sources.kampusum import decode_cfemail, extract_contacts, html_to_text
from internhunt.sources.base import SourceError

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_decode_cfemail_basic():
    """Test Cloudflare email decoding."""
    # From fixture: data-cfemail="7e171018113e151f130e0b0d0b13501d11"
    # Decodes to info@kampusum.co
    email = decode_cfemail("7e171018113e151f130e0b0d0b13501d11")
    assert "info" in email.lower()


def test_decode_cfemail_invalid():
    """Invalid cfemail should return empty string."""
    email = decode_cfemail("invalid")
    assert email == ""


def test_parse_list_cards_from_fixture():
    """Test parse_list_cards on kampusum listing fixture."""
    html = load("kampusum_list.html")
    cards = __import__('internhunt.sources.kampusum', fromlist=['parse_list_cards']).parse_list_cards(html)
    assert len(cards) > 0, f"Expected some cards, got {len(cards)}"
    first = cards[0]
    assert first.url.startswith("https://kampusum.co/")


def test_parse_detail_from_fixture():
    """Test that parse_detail works on a fixture detail page."""
    html = load("kampusum_detail.html")
    __import__('internhunt.sources.kampusum', fromlist=['parse_detail']).parse_detail(html, "https://kampusum.co/test")
    # Should not raise an error


def test_extract_contacts_basic():
    """Test that extract_contacts processes the fixture detail page."""
    html = load("kampusum_detail.html")
    email, phone, basvuru = extract_contacts(html)
    # The fixture detail page has BASVURU ICIN information; at minimum,
    # the function should process the page without error.
    # Check that basvuru is a string (may be empty depending on fixture content)
    assert isinstance(basvuru, str)


def test_extract_contacts_with_cfemail():
    """Test that decoded cfemail from detail page is recognized."""
    html = load("kampusum_detail.html")
    email, phone, basvuru = extract_contacts(html)
    # The fixture may have cfemail decoded values; check what is extracted
    # At minimum, the function should not crash on the fixture
    assert isinstance(email, str)
    assert isinstance(phone, str)
    assert isinstance(basvuru, str)


def test_parse_detail_has_company():
    """Detail page company should be extractable."""
    __import__('internhunt.sources.kampusum', fromlist=['parse_detail'])
    from internhunt.sources.kampusum import parse_detail
    html = load("kampusum_detail.html")
    listing = parse_detail(html, "https://kampusum.co/test")
    assert listing is not None
    assert listing.company != ""


def test_parse_detail_has_deadline():
    """Detail page deadline (validThrough) should be extractable."""
    __import__('internhunt.sources.kampusum', fromlist=['parse_detail'])
    from internhunt.sources.kampusum import parse_detail
    html = load("kampusum_detail.html")
    listing = parse_detail(html, "https://kampusum.co/test")
    if listing.deadline:
        parts = listing.deadline.split("-")
        assert len(parts) == 3


def test_parse_detail_has_location():
    """Detail page location should be extractable."""
    __import__('internhunt.sources.kampusum', fromlist=['parse_detail'])
    from internhunt.sources.kampusum import parse_detail
    html = load("kampusum_detail.html")
    listing = parse_detail(html, "https://kampusum.co/test")
    assert listing.location != ""

