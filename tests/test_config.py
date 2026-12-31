"""Config loading: defaults -> config.yaml -> INTERNHUNT_* env vars."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from internhunt.config import (
    DEFAULT_CITIES,
    DEFAULT_KEYWORDS,
    ConfigError,
    default_config,
    load_config,
    project_root,
)


def test_defaults_have_spec_values():
    cfg = default_config()
    assert cfg.keywords == DEFAULT_KEYWORDS
    assert "makine mühendisliği stajı" in cfg.keywords
    assert "mechanical engineering intern" in cfg.keywords
    assert cfg.cities == DEFAULT_CITIES
    assert cfg.cities == ["İstanbul", "Kocaeli", "Bursa", "İzmir", "Sakarya", "Ankara"]
    assert cfg.catch_up_hours == 20
    assert cfg.host == "127.0.0.1"
    assert cfg.db_path == project_root() / "data" / "internhunt.db"


def test_empty_yaml_file_falls_back_to_defaults(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text("", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.keywords == DEFAULT_KEYWORDS
    assert cfg.port == 8000
    assert cfg.delay_min == 1.5 and cfg.delay_max == 4.0
    assert cfg.config_path == path


def test_missing_explicit_file_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.yaml")


def test_yaml_values_override_defaults(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "keywords:\n  - özel kelime\n"
        "port: 9000\n"
        "catch_up_hours: 6\n"
        "db_path: custom/other.db\n"
        "delay_seconds:\n  min: 0.5\n  max: 2.0\n"
        "seed_demo_data: false\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.keywords == ["özel kelime"]
    assert cfg.port == 9000
    assert cfg.catch_up_hours == 6
    assert cfg.delay_min == 0.5 and cfg.delay_max == 2.0
    assert cfg.seed_demo_data is False
    # Relative DB paths resolve against the project root, not the cwd.
    assert cfg.db_path == project_root() / "custom" / "other.db"


def test_env_overrides_yaml(tmp_path: Path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("port: 9000\ncatch_up_hours: 6\n", encoding="utf-8")
    monkeypatch.setenv("INTERNHUNT_PORT", "8123")
    monkeypatch.setenv("INTERNHUNT_CATCH_UP_HOURS", "5")
    monkeypatch.setenv("INTERNHUNT_DB_PATH", str(tmp_path / "env.db"))
    monkeypatch.setenv("INTERNHUNT_KEYWORDS", json.dumps(["a", "b"]))
    monkeypatch.setenv("INTERNHUNT_AUTH_PASSWORD", "hunter2")
    cfg = load_config(path)
    assert cfg.port == 8123
    assert cfg.catch_up_hours == 5
    assert cfg.db_path == tmp_path / "env.db"
    assert cfg.keywords == ["a", "b"]
    assert cfg.auth_password == "hunter2"


def test_env_list_also_accepts_semicolons(monkeypatch):
    monkeypatch.setenv("INTERNHUNT_CITIES", "İstanbul;Bursa")
    cfg = load_config(path=None)
    assert cfg.cities == ["İstanbul", "Bursa"]


def test_repo_config_yaml_is_valid():
    """The committed config.yaml must load cleanly (executable source of truth)."""
    cfg = load_config()
    assert cfg.config_path == project_root() / "config.yaml"
    assert "makine mühendisliği stajı" in cfg.keywords
    assert "İstanbul" in cfg.cities
    # Validate sources dict exists and has expected keys (but don't assert values:
    # users may enable sources in their working config.yaml).
    assert isinstance(cfg.sources, dict)
    for key in ("youthall", "kariyernet", "youthside", "pagewatcher"):
        assert key in cfg.sources, f"missing source key: {key}"
        assert isinstance(cfg.sources[key], bool)
    assert "anadolu-isuzu" in cfg.youthside_slugs
    # Real scrapes start clean; dev data is seeded manually (seed-demo).
    assert cfg.seed_demo_data is False


def test_default_sources_are_disabled_by_default():
    """DEFAULT_SOURCES must keep risky adapters disabled by default."""
    from internhunt.config import DEFAULT_SOURCES
    # youthall ships disabled: its ToS prohibit scraping (AGENTS.md).
    assert DEFAULT_SOURCES["youthall"] is False
    assert DEFAULT_SOURCES["kariyernet"] is False
    assert DEFAULT_SOURCES["linkedin"] is False


def test_invalid_delay_range_raises(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text("delay_seconds:\n  min: 5.0\n  max: 1.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="delay_seconds"):
        load_config(path)


def test_linkedin_pacing_defaults_match_shipped_configs(tmp_path: Path):
    from internhunt.config import LinkedInSettings, project_root

    assert LinkedInSettings().to_public_dict() == {
        "max_searches_per_run": 2,
        "search_delay_seconds": {"min": 30.0, "max": 60.0},
        "cooldown_hours": 12.0,
        "posted_within_days": 14,
        "expire_unseen_days": 75,
        "searches": (),
    }
    for name in ("config.yaml", "config.example.yaml"):
        shipped = load_config(project_root() / name).linkedin
        assert replace(shipped, searches=()) == LinkedInSettings()
        assert len(shipped.searches) == 6 and ("yaz stajı", "İstanbul") in shipped.searches

    path = tmp_path / "config.yaml"
    path.write_text("linkedin:\n  posted_within_days: -1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="posted_within_days"):
        load_config(path)


def test_kariyernet_pacing_defaults_match_shipped_configs(tmp_path: Path):
    from internhunt.config import KariyerNetSettings, project_root

    expected = {"max_searches_per_run": 6, "cooldown_hours": 20.0, "expire_unseen_days": 30, "searches": ()}
    assert KariyerNetSettings().to_public_dict() == expected
    for name in ("config.yaml", "config.example.yaml"):
        shipped = load_config(project_root() / name).kariyernet
        assert replace(shipped, searches=()) == KariyerNetSettings()
        assert len(shipped.searches) == 8 and ("yaz stajı", "Kocaeli") in shipped.searches

    path = tmp_path / "config.yaml"
    path.write_text("kariyernet:\n  max_searches_per_run: 0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="max_searches_per_run"):
        load_config(path)


def test_max_workers_default_yaml_and_env(tmp_path: Path, monkeypatch):
    assert default_config().max_workers == 4
    path = tmp_path / "config.yaml"
    path.write_text("max_workers: 2\n", encoding="utf-8")
    assert load_config(path).max_workers == 2
    monkeypatch.setenv("INTERNHUNT_MAX_WORKERS", "1")
    assert load_config(path).max_workers == 1


@pytest.mark.parametrize("value", [0, -3])
def test_max_workers_below_one_raises(tmp_path: Path, value: int):
    path = tmp_path / "config.yaml"
    path.write_text(f"max_workers: {value}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="max_workers must be >= 1"):
        load_config(path)


def test_public_dict_never_exposes_password():
    from dataclasses import replace

    cfg = replace(default_config(), auth_password="hunter2")
    public = cfg.to_public_dict()
    assert public["auth_configured"] is True
    assert "hunter2" not in json.dumps(public, ensure_ascii=False)
    assert default_config().to_public_dict()["auth_configured"] is False


# ------------------------------------------------------ mistakes in config.yaml


def _load(tmp_path: Path, text: str):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def test_settings_left_empty_mean_the_default(tmp_path: Path):
    keys = ("port", "host", "db_path", "catch_up_hours", "max_workers", "watchers", "sources",
            "keywords", "relevance", "linkedin", "seed_demo_data")  # fmt: skip
    text = "".join(f"{key}:\n" for key in keys) + "delay_seconds:\n  min:\ncities:\n  -\n"
    cfg = _load(tmp_path, text)
    default = default_config()
    assert (cfg.port, cfg.host, cfg.db_path) == (default.port, default.host, default.db_path)
    assert (cfg.watchers, cfg.cities, cfg.sources) == ([], default.cities, default.sources)
    assert cfg.warnings == cfg.unlisted_sources == ()


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("port: abc", "port must be a number"),
        ("linkedin:\n  cooldown_hours: çok", "linkedin.cooldown_hours must be a number"),
        ("delay_seconds:\n  min: x", "delay_seconds.min must be a number"),
        ("cities: Istanbul", "cities must be a list"),
        ("watchers: x", "watchers must be a list"),
        ("linkedin: 3", "linkedin must be a mapping"),
        ('sources:\n  youthall: "false"', "sources.youthall must be true or false"),
        ("relevance:\n  negative: satis", "relevance.negative must be a list"),
        ("relevance:\n  threshold: x", "relevance.threshold must be a number"),
        ('db_path: "C:\\Users\\x"', "not valid YAML"),
        ("max_workers: 0", "max_workers must be >= 1"),
        ("linkedin:\n  searches: [staj]", "linkedin.searches must list keywords under each city"),
        ("kariyernet:\n  searches:\n    Kocaeli: staj", "kariyernet.searches.Kocaeli must be a list"),
    ],
)
def test_a_mistake_names_the_file_and_the_setting(tmp_path: Path, text: str, named: str):
    with pytest.raises(ConfigError) as error:
        _load(tmp_path, text)
    assert named in str(error.value)
    assert "config.yaml" in str(error.value)


def test_file_that_is_not_utf8(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_bytes("cities: [İzmir]".encode("cp1254"))
    with pytest.raises(ConfigError, match="UTF-8"):
        load_config(path)


def test_misspelled_settings_are_reported(tmp_path: Path):
    cfg = _load(tmp_path, "catchup_hours: 5\nsources:\n  linkedn: true\nlinkedin:\n  cooldown: 1\n")
    assert [w.split(" diye")[0] for w in cfg.warnings] == [
        "config.yaml: catchup_hours",
        "config.yaml: sources.linkedn",
        "config.yaml: linkedin.cooldown",
    ]
    assert "catch_up_hours mi demek istedin?" in cfg.warnings[0]


def test_sources_an_older_config_does_not_name(tmp_path: Path):
    cfg = _load(tmp_path, "sources:\n  linkedin: true\n  youthall: false\n")
    assert "baykar" in cfg.unlisted_sources
    assert not {"linkedin", "youthall", "youthside"} & set(cfg.unlisted_sources)


def test_committed_configs_have_no_warnings():
    for name in ("config.yaml", "config.example.yaml"):
        cfg = load_config(project_root() / name)
        assert (cfg.warnings, cfg.unlisted_sources) == ((), ())


def test_the_retired_reminders_setting_is_accepted_silently(tmp_path: Path):
    cfg = _load(tmp_path, "reminders:\n  - name: x\n")
    assert cfg.warnings == () and "reminders" not in cfg.to_public_dict()
