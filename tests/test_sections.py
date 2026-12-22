"""Listings page sections, sort dropdown and date display."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from internhunt.formatting import days_left_label, days_until, format_date, format_datetime
from internhunt.sections import group_listings, section_key

TODAY = date(2026, 12, 21)


def _listing(**fields) -> dict:
    base = {
        "kind": "listing",
        "status": "new",
        "starred": False,
        "relevant": True,
        "relevance": 5,
        "deadline": "",
    }
    return {**base, **fields}


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, "match"),
        ({"relevance": 0}, "unsure"),
        ({"relevant": False, "relevance": -5}, "irrelevant"),
        ({"deadline": "2026-12-21"}, "closing"),
        ({"deadline": "2026-12-28"}, "closing"),
        ({"deadline": "2026-12-29"}, "match"),
        ({"deadline": "2026-12-20"}, "closed"),
        ({"deadline": "yakında"}, "match"),
        ({"deadline": None}, "match"),
        ({"starred": True}, "saved"),
        ({"status": "saved"}, "saved"),
        # A saved listing about to close is the most urgent one of all ...
        ({"status": "saved", "deadline": "2026-12-22"}, "closing"),
        # ... and one that was missed stays where the user kept it.
        ({"status": "saved", "deadline": "2026-12-01"}, "saved"),
        ({"status": "applied", "deadline": "2026-12-22"}, "applied"),
        ({"status": "interview"}, "applied"),
        ({"status": "rejected", "starred": True}, "closed"),
        ({"status": "ignored"}, "closed"),
        ({"status": "expired"}, "closed"),
        ({"kind": "page_change", "relevance": None}, "watch"),
        ({"kind": "page_change", "relevance": None, "status": "ignored"}, "closed"),
        # Off-topic listings never reach the top section.
        ({"relevant": False, "deadline": "2026-12-22"}, "irrelevant"),
    ],
)
def test_section_key(fields, expected):
    assert section_key(_listing(**fields), TODAY) == expected


def test_groups_keep_input_order_and_skip_empty_sections():
    items = [_listing(id=1), _listing(id=2, status="applied"), _listing(id=3)]
    groups = group_listings(items, TODAY)
    assert [(g["key"], [i["id"] for i in g["listings"]]) for g in groups] == [
        ("match", [1, 3]),
        ("applied", [2]),
    ]


def test_closing_section_is_nearest_deadline_first():
    items = [_listing(id=1, deadline="2026-12-28"), _listing(id=2, deadline="2026-12-22")]
    [group] = group_listings(items, TODAY)
    assert [i["id"] for i in group["listings"]] == [2, 1]


def test_closed_section_is_collapsed_unless_it_is_the_only_one():
    closed = _listing(status="expired")
    assert group_listings([closed], TODAY)[0]["open"] is True
    assert [g["open"] for g in group_listings([_listing(), closed], TODAY)] == [True, False]


def test_date_formatting():
    assert format_date("2026-12-31") == "31 Ara 2026"
    assert format_date("2027-08-05T10:00:00+00:00") == "5 Ağu 2027"
    assert format_date("Belirtilmemiş") == "Belirtilmemiş"
    assert format_date(None) == ""
    assert format_datetime("bozuk") == "bozuk"
    assert days_until("2026-12-24", TODAY) == 3
    assert days_until("", TODAY) is None


@pytest.mark.parametrize(
    ("offset", "label"),
    [(-1, "Süresi geçti"), (0, "Bugün son gün"), (1, "Yarın son gün"), (9, "9 gün kaldı")],
)
def test_days_left_label(offset, label):
    assert days_left_label((date.today() + timedelta(days=offset)).isoformat()) == label


def test_page_lists_every_result_once(client):
    text = client.get("/listings").text
    total = len(client.get("/api/listings").json()["items"])
    assert text.count('<article class="card">') == total
    assert f"<strong>{total} ilan</strong>" in text


def test_combined_sort_value(client):
    text = client.get("/listings", params={"sort": "company:asc", "status": "new"}).text
    assert '<option value="company:asc" selected>' in text
    assert "sort=company&amp;order=asc" in text  # CSV link uses the API's own params
    assert text == client.get(
        "/listings", params={"sort": "company", "order": "asc", "status": "new"}
    ).text


def test_deadline_sort_puts_missing_deadlines_last(client):
    db = client.app.state.db
    with db.connection() as conn:
        conn.execute("UPDATE listings SET status='applied', deadline='' WHERE id = 1")
        conn.execute("UPDATE listings SET status='applied', deadline='2027-06-01' WHERE id = 2")
    text = client.get("/listings", params={"sort": "deadline:asc", "status": "applied"}).text
    assert text.index('href="/listings/2"') < text.index('href="/listings/1"')


def test_partial_names_active_filters(client):
    text = client.get(
        "/listings", params={"city": "Kocaeli", "starred": "true"}, headers={"HX-Request": "true"}
    ).text
    assert "Filtre: Kocaeli, Yıldızlı" in text
