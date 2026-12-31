"""Relevance scoring/filtering (relevance.py) and how the pages use it.

The titles below are real listings from a live database (Dec 2026).
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

from internhunt.app import create_app
from internhunt.config import load_config
from internhunt.db import Database, parse_listing_filters
from internhunt.relevance import RelevanceRules, annotate, fold, query_listings, score

RULES = RelevanceRules()


@pytest.mark.parametrize(
    "title",
    [
        "Stajyer Makine Mühendisi",
        "Üretim Planlama Proje Stajyeri 🚀",
        "Ürün Geliştirme Proje Stajyeri",
        "Otobüs Üretim Proje Stajyeri",
        "Engineering Intern - Service",
        "Intern, Quality Engrg",
        "Mechanical Design Intern",
        "Ar-Ge Stajyeri (Makine Tasarım)",
    ],
)
def test_mechanical_titles_are_relevant(title):
    assert score(title).score >= 2


@pytest.mark.parametrize(
    "title",
    [
        "Yazılım Stajyeri",
        "Marketing Intern - Lalamove — İstanbul İş İlanları",
        "İnsan Kaynakları Stajyeri (Zorunlu)",
        "Pazarlama ve Sosyal Medya Stajyeri",
        "2027 Financial Analyst Intern",
        "Information Technology Intern (6 Months)",
        "Maliyet Muhasebe Proje Stajyeri 🚀",
        "Cyber Security Intern",
        "QA Intern",
        "Part-Time Working Student (Software Engineer)",
        "Part Time Working Student (Quality Control Technician) (MYO Student)",
        "Uzun Dönem İş Geliştirme Stajyeri",
        "People & Culture Partner HGenius Intern",
    ],
)
def test_off_topic_titles_are_irrelevant(title):
    assert score(title).score < 0


@pytest.mark.parametrize(
    "title",
    ["Turkcell GNÇYTNK Talent Camp", "Kotalents Gelecek Nesil Stajyer Programı", "Supply Management Intern"],
)
def test_generic_programs_are_neutral_not_hidden(title):
    assert score(title).score == 0


def test_short_terms_match_whole_words_only():
    assert fold("İSTANBUL") == "istanbul"
    # "it" must not match inside "with"/"Kitchen", "ai" not inside "Maintenance".
    assert score("Maintenance Intern with Kitchen Team").score > 0
    assert any("it" == r.split(" ", 1)[1] for r in score("IT Intern").reasons)


def test_turkish_suffixes_still_match():
    assert any("makine" in r for r in score("Makinesi Bölümü Stajı").reasons)


def test_description_bonus_is_capped():
    text = "makine mühendisliği, mechanical engineering, makina mühendisliği"
    assert score("Staj Programı", text).score == 2


def test_protected_listings_are_never_hidden():
    base = {"title": "Marketing Intern", "description": "", "kind": "listing", "status": "new"}
    assert annotate(dict(base), RULES)["relevant"] is False
    assert annotate(dict(base, status="saved"), RULES)["relevant"] is True
    assert annotate(dict(base, status="applied"), RULES)["relevant"] is True
    page = annotate({"title": "x", "kind": "page_change"}, RULES)
    assert page["relevant"] is True and page["relevance"] is None


def test_config_adds_and_ignores_terms(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "relevance:\n"
        "  threshold: 2\n"
        "  positive: [lojistik]\n"
        "  negative: [{term: tekstil, weight: 9}]\n"
        "  ignore: [sustainability]\n",
        encoding="utf-8",
    )
    rules = load_config(path).relevance
    assert rules.threshold == 2
    assert score("Lojistik Stajyeri", rules=rules).score == 3
    assert score("Tekstil Stajyeri", rules=rules).score == -9
    assert score("Sustainability Intern", rules=rules).score == 0


def _client_with(tmp_path, titles: list[str]):
    from internhunt.config import default_config

    cfg = replace(default_config(), db_path=tmp_path / "r.db", seed_demo_data=False)
    db = Database(cfg.db_path)
    db.init()
    for title in titles:
        db.insert_listing({"title": title, "company": "C", "sources": ["linkedin"]})
    return TestClient(create_app(cfg), base_url="http://127.0.0.1")


def _query(client, **filters):
    return query_listings(client.app.state.db, RelevanceRules(), {**parse_listing_filters(QueryParams()), **filters})


def test_irrelevant_listings_are_hidden_by_default(tmp_path):
    with _client_with(tmp_path, ["Stajyer Makine Mühendisi", "Marketing Intern"]) as client:
        listings, hidden = _query(client)
        assert [item["title"] for item in listings] == ["Stajyer Makine Mühendisi"]
        assert hidden == 1
        assert listings[0]["relevance"] >= 2

        everything, hidden = _query(client, show_irrelevant=True)
        assert (len(everything), hidden) == (2, 0)


def test_sort_by_relevance(tmp_path):
    titles = ["Supply Management Intern", "Stajyer Makine Mühendisi", "Quality Intern"]
    with _client_with(tmp_path, titles) as client:
        listings, _hidden = _query(client, sort="relevance")
        assert listings[0]["title"] == "Stajyer Makine Mühendisi"
        assert listings[-1]["title"] == "Supply Management Intern"


def test_ui_shows_hidden_count_and_toggle(tmp_path):
    with _client_with(tmp_path, ["Stajyer Makine Mühendisi", "Marketing Intern"]) as client:
        page = client.get("/listings").text
        assert "1 alakasız gizli" in page
        assert "Alakasızları göster" in page
        assert "Marketing Intern" not in page
        shown = client.get("/listings", params={"show_irrelevant": "true"}).text
        assert "Marketing Intern" in shown and "Alakasız (" in shown


def test_cached_scores_cannot_be_changed_through_a_result():
    first = score("Makine Stajyeri")
    first.reasons.append("tampered")
    assert score("Makine Stajyeri").reasons == ["+4 makine"]


def test_different_rules_do_not_share_a_cached_score():
    assert score("Kaynak Stajyeri").score == 0
    rules = RelevanceRules.from_config({"positive": ["kaynak"]})
    assert score("Kaynak Stajyeri", rules=rules).score == 3


@pytest.mark.parametrize(
    "text",
    [
        "Üniversitelerin Makine, Uçak, Otomotiv Mühendisliği bölümlerinde okuyan",
        "students in mechanical, electrical-electronics or industrial engineering",
        "Makina / Mekatronik Mühendisliği",
    ],
)
def test_department_lists_name_mechanical_engineering(text):
    assert score("Staj Programı", text).score == 2


@pytest.mark.parametrize(
    "text",
    ["Makine öğrenmesi ve yazılım mühendisliği", "makine elemanları. Yazılım mühendisliği bölümü"],
)
def test_other_uses_of_makine_are_not_a_department(text):
    assert score("Staj Programı", text).score == 0


def test_a_department_list_never_turns_an_off_topic_title_into_a_match():
    text = "Makine, Bilgisayar Mühendisliği"
    assert score("Yazılım Geliştirme Ar-Ge Mühendisi", text).score == 1
    assert score("Pazarlama Stajyeri", text).score == -3


def test_technician_roles_are_unsure_at_best():
    assert score("Mekanik İmalat / Teknisyen - Tekniker").score == 1
    assert score("Mekanik İmalat Mühendisi / Tekniker").score >= 2


def test_full_time_long_term_program_is_not_hidden():
    title = "MBT Uzun Dönem Yurtdışı Staj Programı"
    assert score(title).score == -2
    assert score(title, "full time internship position, 5 days in a week").score == 0


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Makina Stajyeri", 4),
        ("Ar&Ge Stajyeri", 3),
        ("Ar-Ge Stajyeri", 3),
        ("Motor Teknolojileri - Tasarım", 3),
        ("Commercial Vehicles R&D Intern", 3),
        ("Satış Sonrası Hizmetler Stajyeri", 0),
        ("Satış Stajyeri", -5),
        ("ERP Mühendisi", -3),
        ("Android Stajyeri", -5),
    ],
)
def test_title_terms_added_after_the_december_review(title, expected):
    assert score(title).score == expected


@pytest.mark.parametrize(
    "title", ["Deniz Kargo Stajyeri", "Emlak Stajyeri", "Customer Experience Intern (3 Months)"]
)
def test_off_topic_titles_from_the_first_linkedin_runs_are_hidden(title):
    assert score(title, "", RelevanceRules()).score < 0
