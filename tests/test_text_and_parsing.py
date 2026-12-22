"""Shared text folding (text.py) and adapter parsing helpers (sources/parsing.py)."""

from __future__ import annotations

import pytest

from internhunt.sources.parsing import (
    clean_text,
    find_job_posting,
    html_to_text,
    match_cities,
    parse_tr_date,
    posting_company,
    posting_employment_type,
    posting_location,
)
from internhunt.text import fold, strip_diacritics


def test_fold_treats_every_turkish_i_alike_and_collapses_spaces():
    assert fold("  İSTANBUL \n Işık ") == "istanbul isik"
    assert fold(None) == ""


def test_strip_diacritics_keeps_case_and_dotless_i():
    assert strip_diacritics("Şişli Çağrı") == "Sisli Cagrı"


def test_html_to_text_drops_tags_that_span_lines():
    html = '<p>Önce <a\n  href="https://x.com">bağlantı</a></p><p>Sonra</p>'
    assert html_to_text(html) == "Önce bağlantı\nSonra"


def test_table_cells_split_only_on_request():
    row = "<tr><td>Bölüm</td><td>Makine</td></tr>"
    assert html_to_text(row) == "BölümMakine"
    assert html_to_text(row, split_cells=True) == "Bölüm\nMakine"


def test_clean_text_can_keep_words_around_a_tag_apart():
    assert clean_text("Staj<b>İlanı</b>") == "Stajİlanı"
    assert clean_text("Staj<b>İlanı</b>", tag_as=" ") == "Staj İlanı"


def test_job_posting_is_found_inside_a_graph_after_a_broken_block():
    html = (
        '<script type="application/ld+json">{broken</script>'
        '<script type="application/ld+json">{"@graph": [{"@type": "WebPage"}, '
        '{"@type": ["JobPosting"], "title": "Staj", "employmentType": ["INTERN", "FULL_TIME"], '
        '"hiringOrganization": {"name": " Ford ", "sameAs": "https://ford.com"}, '
        '"jobLocation": {"address": {"addressLocality": "Gebze", "addressCountry": "TR"}}}]}'
        "</script>"
    )
    posting = find_job_posting(html)
    assert posting["title"] == "Staj"
    assert posting_company(posting) == ("Ford", "https://ford.com")
    assert posting_location(posting) == "Gebze, TR"
    assert posting_employment_type(posting) == "INTERN"


def test_posting_helpers_return_empty_text_for_missing_fields():
    assert find_job_posting("<html></html>") is None
    assert posting_company({}) == ("", "")
    assert posting_location({"jobLocation": "Kocaeli"}) == ""
    assert posting_employment_type({"employmentType": []}) == ""


def test_match_cities_ignores_accents_and_reports_misses():
    assert match_cities(["İstanbul", "Istanbul", "Rize"], {"istanbul": "34"}) == (["34"], ["Rize"])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("5 AĞUSTOS 2027", "2027-08-05"), ("1 Kasım 2026", "2026-11-01"), ("31.02.2026", None)],
)
def test_parse_tr_date(raw, expected):
    assert parse_tr_date(raw) == expected
