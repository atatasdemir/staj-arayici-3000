"""Listings page sections, sort dropdown and date display."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest

from internhunt.formatting import days_left_label, days_until, format_date, format_datetime
from internhunt.sections import COMPANY_GROUP_MIN, FRESH_DAYS, group_listings, section_key

TODAY = date(2026, 12, 21)


def _listing(**fields) -> dict:
    base = {
        "kind": "listing",
        "status": "new",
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
        ({"status": "saved"}, "saved"),
        # A saved listing about to close is the most urgent one of all ...
        ({"status": "saved", "deadline": "2026-12-22"}, "closing"),
        # ... and one that was missed stays where the user kept it.
        ({"status": "saved", "deadline": "2026-12-01"}, "saved"),
        ({"status": "applied", "deadline": "2026-12-22"}, "applied"),
        ({"status": "interview"}, "applied"),
        ({"status": "rejected"}, "closed"),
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


def _many(count=COMPANY_GROUP_MIN, start=1, **fields) -> list[dict]:
    return [_listing(**{"id": start + i, "company": "Baykar", **fields}) for i in range(count)]


def _rows(section) -> list[tuple[str, list[int]]]:
    return [(e["company"], [item["id"] for item in e["listings"]]) for e in section["entries"]]


def test_a_company_with_many_listings_becomes_one_entry():
    first, last = _listing(id=100, company="Otis"), _listing(id=101, company="Isuzu")
    many = _many(deadline="2027-01-15")
    many[1]["company"] = "BAYKAR"
    [section] = group_listings([first, *many, last], TODAY)
    assert _rows(section) == [("", [100]), ("Baykar", [1, 2, 3, 4, 5, 6]), ("", [101])]
    group = section["entries"][1]
    assert (group["deadline"], group["same_deadline"], group["open"]) == ("2027-01-15", True, False)
    assert len(section["listings"]) == 8  # the section still counts every listing


def test_few_or_unnamed_listings_are_not_grouped():
    items = _many(COMPANY_GROUP_MIN - 1) + _many(start=50, company="")
    [section] = group_listings(items, TODAY)
    assert all(company == "" for company, _ in _rows(section))


def test_saved_listing_stays_outside_its_company_group():
    items = _many(COMPANY_GROUP_MIN + 1, deadline="2026-12-24")
    items[2]["status"] = "saved"
    [section] = group_listings(items, TODAY)
    assert _rows(section) == [("Baykar", [1, 2, 4, 5, 6, 7]), ("", [3])]


def test_group_shows_its_nearest_deadline():
    items = _many(deadline="2027-02-01")
    items[3]["deadline"] = "2027-01-15"
    items[4]["deadline"] = None
    group = group_listings(items, TODAY)[0]["entries"][0]
    assert (group["deadline"], group["same_deadline"]) == ("2027-01-15", False)


def test_a_group_is_open_only_when_nothing_else_is_on_the_page():
    assert group_listings(_many(), TODAY)[0]["entries"][0]["open"] is True
    sections = group_listings([*_many(), _listing(id=50, status="applied")], TODAY)
    assert sections[0]["entries"][0]["open"] is False


def test_new_arrivals_have_their_own_section_with_clear_matches_first():
    def seen(days, **fields):
        return _listing(first_seen=(datetime.now(timezone.utc) - timedelta(days=days)).isoformat(), **fields)

    items = [
        seen(0, id=1, relevance=0),
        seen(1, id=2),
        seen(FRESH_DAYS + 1, id=3),
        seen(0, id=4, status="saved"),
        seen(0, id=5, relevant=False),
        seen(0, id=6, deadline=TODAY.isoformat()),
    ]
    groups = {g["key"]: [i["id"] for i in g["listings"]] for g in group_listings(items, TODAY)}
    assert groups == {"closing": [6], "fresh": [2, 1], "match": [3], "saved": [4], "irrelevant": [5]}


def test_page_changes_come_before_the_listings():
    items = [_listing(id=1), _listing(id=2, kind="page_change", relevance=None)]
    assert [g["key"] for g in group_listings(items, TODAY)] == ["watch", "match"]


@pytest.mark.parametrize("fields", [{"status": "applied"}, {"status": "saved"}])
def test_the_users_own_sections_are_never_grouped(fields):
    [section] = group_listings(_many(**fields), TODAY)
    assert len(section["entries"]) == COMPANY_GROUP_MIN


def _result_count(client) -> int:
    rows = client.get("/api/listings/export").content.decode("utf-8-sig")
    return len(list(csv.DictReader(io.StringIO(rows))))


def test_page_folds_a_company_group(client):
    db = client.app.state.db
    for i in range(COMPANY_GROUP_MIN):
        db.insert_listing({"title": f"Makine Stajyeri {i}", "company": "Baykar", "deadline": "2099-01-15"})
    text = client.get("/listings").text
    assert text.count('data-keep-open="company-fresh-baykar"') == 1
    assert f'<span class="count">{COMPANY_GROUP_MIN} ilan</span>' in text
    assert text.count('<article class="card">') == _result_count(client)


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
    total = _result_count(client)
    assert text.count('<article class="card">') == total
    assert f"<strong>{total} ilan</strong>" in text


def test_combined_sort_value(client):
    text = client.get("/listings", params={"sort": "company:asc", "status": "new"}).text
    assert '<option value="company:asc" selected>' in text
    assert "sort=company&amp;order=asc" in text  # CSV link keeps the choice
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
        "/listings", params={"city": "Kocaeli", "show_irrelevant": "true"}, headers={"HX-Request": "true"}
    ).text
    assert "Filtre: Kocaeli, Alakasızlar dahil" in text


def test_best_matches_come_first_inside_a_company_group():
    items = _many()
    items[4]["relevance"] = 9
    items[1]["relevance"] = 2
    group = group_listings(items, TODAY)[0]["entries"][0]
    assert [item["id"] for item in group["listings"]] == [5, 1, 3, 4, 6, 2]
