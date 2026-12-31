"""Configuration loading: built-in defaults -> config.yaml -> INTERNHUNT_* env vars.

Environment variables (all optional):
    INTERNHUNT_CONFIG            path to the YAML file (default: <runtime_dir()>/config.yaml)
    INTERNHUNT_DB_PATH           SQLite file path; relative paths resolve to runtime_dir()
    INTERNHUNT_CATCH_UP_HOURS    int
    INTERNHUNT_HOST              str
    INTERNHUNT_PORT              int
    INTERNHUNT_DELAY_MIN / INTERNHUNT_DELAY_MAX   float seconds
    INTERNHUNT_MAX_WORKERS       int >= 1; sources scraped in parallel (1 = sequential)
    INTERNHUNT_KEYWORDS / INTERNHUNT_CITIES       JSON array, or semicolon-separated values
    INTERNHUNT_AUTH_PASSWORD     single-user password (env-only; never stored in config.yaml)
    INTERNHUNT_SEED_DEMO_DATA    1/0/true/false
"""

from __future__ import annotations

import difflib
import json
import os
import sys
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import yaml

from internhunt.relevance import RelevanceRules
from internhunt.sources import DEFAULT_SOURCES

PACKAGE_DIR = Path(__file__).resolve().parent


class ConfigError(ValueError):
    """config.yaml cannot be used; the message names the file and the setting."""

DEFAULT_KEYWORDS: list[str] = [
    "makine mühendisliği stajı",
    "mechanical engineering intern",
    "staj",
    "otomotiv staj",
    "üretim mühendisliği staj",
    "yaz stajı",
    "stajyer",
]

DEFAULT_CITIES: list[str] = ["İstanbul", "Kocaeli", "Bursa", "İzmir", "Sakarya", "Ankara"]


def is_frozen() -> bool:
    """True when running as the PyInstaller-built executable."""
    return getattr(sys, "frozen", False)


def assets_dir() -> Path:
    """Directory holding the read-only files shipped with the app (templates/, static/)."""
    if is_frozen():
        return Path(sys._MEIPASS) / "internhunt"
    return PACKAGE_DIR


def project_root() -> Path:
    """The directory containing pyproject.toml (falls back to the current directory)."""
    for parent in PACKAGE_DIR.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return Path.cwd()


def runtime_dir() -> Path:
    """Base directory for config.yaml, data/ and relative DB paths.

    Frozen: the folder containing the .exe, whatever the working directory.
    Unfrozen: the working directory if it has a config.yaml, else the project
    root - so running from a subfolder or from cron still finds the same database.
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    cwd = Path.cwd()
    if (cwd / "config.yaml").is_file():
        return cwd
    return project_root()


def ensure_config_file() -> None:
    """Frozen only: put the bundled default config.yaml next to the .exe if there is none."""
    if not is_frozen() or _env("INTERNHUNT_CONFIG"):
        return
    target = runtime_dir() / "config.yaml"
    if target.exists():
        return
    try:
        content = (assets_dir() / "config.example.yaml").read_bytes()
        with target.open("xb") as file:
            file.write(content)
    except FileExistsError:
        pass  # another instance created it first
    except OSError as exc:
        print(f"warning: could not create {target}, using built-in defaults ({exc})")
    else:
        print(f"Created {target}")


@dataclass(frozen=True)
class LinkedInSettings:
    """Pacing for the LinkedIn adapter (config.yaml ``linkedin:``).

    LinkedIn rate limits logged-out search by volume, so a run sends at most
    ``max_searches_per_run`` keyword/city searches, the longest-waiting ones
    first. After a block (429/403/999/authwall) LinkedIn is left alone for
    ``cooldown_hours``. ``posted_within_days`` limits searches to recent
    postings (0 = any age). No run sees every posting, so listings are marked
    expired after ``expire_unseen_days`` without being seen (0 = never).
    ``searches`` lists the (keyword, city) searches of this source; empty means
    every one of ``keywords`` in every one of ``cities``.
    """

    max_searches_per_run: int = 2
    search_delay_min: float = 30.0
    search_delay_max: float = 60.0
    cooldown_hours: float = 12.0
    posted_within_days: int = 14
    expire_unseen_days: int = 75
    searches: tuple[tuple[str, str], ...] = ()

    def to_public_dict(self) -> dict:
        return {
            "max_searches_per_run": self.max_searches_per_run,
            "search_delay_seconds": {"min": self.search_delay_min, "max": self.search_delay_max},
            "cooldown_hours": self.cooldown_hours,
            "posted_within_days": self.posted_within_days,
            "expire_unseen_days": self.expire_unseen_days,
            "searches": self.searches,
        }


def _mapping(data: dict, key: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be a mapping (indented key: value lines)")
    return value


def _number(data: dict, key: str, default, kind: type, section: str = ""):
    """An int/float setting; `kind` converts it, so a quoted "20" works too."""
    value = data.get(key, default)
    try:
        if isinstance(value, bool):
            raise TypeError
        return kind(value)
    except (TypeError, ValueError):
        name = f"{section}.{key}" if section else key
        raise ValueError(f"{name} must be a number, got {value!r}") from None


def _flag(data: dict, key: str, default: bool, section: str = "") -> bool:
    """A real YAML boolean: the text "false" would otherwise count as true."""
    value = data.get(key, default)
    if not isinstance(value, bool):
        name = f"{section}.{key}" if section else key
        raise ValueError(f"{name} must be true or false without quotes, got {value!r}")
    return value


def _searches(data: dict, section: str) -> tuple[tuple[str, str], ...]:
    """``searches: {city: [keyword, ...]}`` as (keyword, city) pairs."""
    name = f"{section}.searches"
    value = data.get("searches", {})
    if not isinstance(value, dict):
        raise ValueError(f"{name} must list keywords under each city")
    pairs = []
    for city, keywords in value.items():
        if not isinstance(keywords, list):
            raise ValueError(f'{name}.{city} must be a list (one "- keyword" per line)')
        pairs += [(str(keyword).strip(), str(city).strip()) for keyword in keywords]
    return tuple(dict.fromkeys(pair for pair in pairs if all(pair)))


def _linkedin_settings(data: dict) -> LinkedInSettings:
    default = LinkedInSettings()
    delay = _mapping(data, "search_delay_seconds")
    where = "linkedin"
    settings = LinkedInSettings(
        max_searches_per_run=_number(
            data, "max_searches_per_run", default.max_searches_per_run, int, where
        ),
        search_delay_min=_number(
            delay, "min", default.search_delay_min, float, "linkedin.search_delay_seconds"
        ),
        search_delay_max=_number(
            delay, "max", default.search_delay_max, float, "linkedin.search_delay_seconds"
        ),
        cooldown_hours=_number(data, "cooldown_hours", default.cooldown_hours, float, where),
        posted_within_days=_number(
            data, "posted_within_days", default.posted_within_days, int, where
        ),
        expire_unseen_days=_number(
            data, "expire_unseen_days", default.expire_unseen_days, int, where
        ),
        searches=_searches(data, where),
    )
    if settings.max_searches_per_run < 1:
        raise ValueError("linkedin.max_searches_per_run must be >= 1")
    if not 0 <= settings.search_delay_min <= settings.search_delay_max:
        raise ValueError("linkedin.search_delay_seconds: need 0 <= min <= max")
    if settings.cooldown_hours < 0:
        raise ValueError("linkedin.cooldown_hours must be >= 0")
    if settings.posted_within_days < 0:
        raise ValueError("linkedin.posted_within_days must be >= 0")
    if settings.expire_unseen_days < 0:
        raise ValueError("linkedin.expire_unseen_days must be >= 0")
    return settings


@dataclass(frozen=True)
class KariyerNetSettings:
    """Pacing for the Kariyer.net adapter (config.yaml ``kariyernet:``).

    A run sends at most ``max_searches_per_run`` keyword/city searches, the
    longest-waiting ones first. After a refusal (403/429) the site is left alone
    for ``cooldown_hours``. Listings expire after ``expire_unseen_days`` without
    being seen (0 = never). ``searches`` works as for LinkedIn.
    """

    max_searches_per_run: int = 6
    cooldown_hours: float = 20.0
    expire_unseen_days: int = 30
    searches: tuple[tuple[str, str], ...] = ()

    def to_public_dict(self) -> dict:
        return asdict(self)


def _kariyernet_settings(data: dict) -> KariyerNetSettings:
    default = KariyerNetSettings()
    where = "kariyernet"
    settings = KariyerNetSettings(
        max_searches_per_run=_number(
            data, "max_searches_per_run", default.max_searches_per_run, int, where
        ),
        cooldown_hours=_number(data, "cooldown_hours", default.cooldown_hours, float, where),
        expire_unseen_days=_number(
            data, "expire_unseen_days", default.expire_unseen_days, int, where
        ),
        searches=_searches(data, where),
    )
    if settings.max_searches_per_run < 1:
        raise ValueError("kariyernet.max_searches_per_run must be >= 1")
    if settings.cooldown_hours < 0:
        raise ValueError("kariyernet.cooldown_hours must be >= 0")
    if settings.expire_unseen_days < 0:
        raise ValueError("kariyernet.expire_unseen_days must be >= 0")
    return settings


@dataclass(frozen=True)
class Config:
    keywords: list[str]
    cities: list[str]
    db_path: Path
    catch_up_hours: int
    host: str
    port: int
    delay_min: float
    delay_max: float
    auth_password: str | None
    sources: dict[str, bool]
    youthside_slugs: list[str]
    watchers: list[dict]
    seed_demo_data: bool
    config_path: Path | None = field(default=None)
    max_workers: int = 4
    relevance: RelevanceRules = field(default_factory=RelevanceRules)
    kockariyerim_companies: list[str] = field(default_factory=list)
    hirex_orgs: list[str] = field(default_factory=lambda: ["mercedes-benz-turk"])
    hrpeak_sites: list[str] = field(default_factory=lambda: ["https://kariyer.roketsan.com.tr"])
    linkedin: LinkedInSettings = field(default_factory=LinkedInSettings)
    kariyernet: KariyerNetSettings = field(default_factory=KariyerNetSettings)
    # Misspelled settings, shown on Ayarlar and at startup.
    warnings: tuple[str, ...] = ()
    # Sources that are off because config.yaml, older than they are, does not name them.
    unlisted_sources: tuple[str, ...] = ()

    def to_public_dict(self) -> dict:
        """JSON-safe view for the API/UI: reveals only whether a password is set."""
        return {
            "keywords": self.keywords,
            "cities": self.cities,
            "db_path": str(self.db_path),
            "catch_up_hours": self.catch_up_hours,
            "host": self.host,
            "port": self.port,
            "delay_seconds": {"min": self.delay_min, "max": self.delay_max},
            "max_workers": self.max_workers,
            "auth_configured": bool(self.auth_password),
            "sources": self.sources,
            "youthside_slugs": self.youthside_slugs,
            "kockariyerim_companies": self.kockariyerim_companies,
            "hirex_orgs": self.hirex_orgs,
            "hrpeak_sites": self.hrpeak_sites,
            "watchers": self.watchers,
            "seed_demo_data": self.seed_demo_data,
            "relevance": {
                "enabled": self.relevance.enabled,
                "threshold": self.relevance.threshold,
            },
            "linkedin": self.linkedin.to_public_dict(),
            "kariyernet": self.kariyernet.to_public_dict(),
            "config_path": str(self.config_path) if self.config_path else None,
            "warnings": list(self.warnings),
            "unlisted_sources": list(self.unlisted_sources),
        }


def default_config() -> Config:
    """Built-in defaults, ignoring config.yaml and the environment."""
    return Config(
        keywords=list(DEFAULT_KEYWORDS),
        cities=list(DEFAULT_CITIES),
        db_path=runtime_dir() / "data" / "internhunt.db",
        catch_up_hours=20,
        host="127.0.0.1",
        port=8000,
        delay_min=1.5,
        delay_max=4.0,
        auth_password=None,
        sources=dict(DEFAULT_SOURCES),
        youthside_slugs=["anadolu-isuzu"],
        watchers=[],
        # Fresh databases stay clean; dev data via `python -m internhunt seed-demo`
        # or INTERNHUNT_SEED_DEMO_DATA=1.
        seed_demo_data=False,
        config_path=None,
    )


def _env(name: str) -> str | None:
    raw = os.environ.get(name, "").strip()
    return raw or None


def _env_list(name: str) -> list[str] | None:
    raw = _env(name)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = None
    if isinstance(value, list):
        items = value
    else:
        items = raw.split(";")
    result = [str(item).strip() for item in items if str(item).strip()]
    return result or None


def _env_int(name: str) -> int | None:
    raw = _env(name)
    return _number({name: raw}, name, None, int) if raw is not None else None


def _env_float(name: str) -> float | None:
    raw = _env(name)
    return _number({name: raw}, name, None, float) if raw is not None else None


def _env_bool(name: str) -> bool | None:
    raw = _env(name)
    if raw is None:
        return None
    lowered = raw.lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name}: cannot parse {raw!r} as a boolean")


def _str_list(data: dict, key: str, fallback: list[str]) -> list[str]:
    value = data.get(key, fallback)
    if not isinstance(value, list):
        raise ValueError(f'{key} must be a list (one "- item" per line), got {value!r}')
    result = [str(item).strip() for item in value if str(item).strip()]
    return result or list(fallback)


def _resolve_path(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = runtime_dir() / path
    return path


def _read_yaml(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"config file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise ValueError("the file is not saved as UTF-8; save it again as UTF-8") from None
    except yaml.YAMLError as exc:
        raise ValueError(
            f"not valid YAML ({exc}). Write Windows paths with / instead of \\"
        ) from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("top level of config.yaml must be a mapping")
    return _without_empty(data)


def _without_empty(value):
    """Drop keys and list items left empty in YAML ("port:"): they mean "not set"."""
    if isinstance(value, dict):
        return {k: _without_empty(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_without_empty(item) for item in value if item is not None]
    return value


# Every setting config.yaml can have; the nested ones are the keys of that section.
_KNOWN_KEYS: dict[str, tuple[str, ...]] = {
    "": (
        "keywords", "cities", "db_path", "catch_up_hours", "host", "port",
        "delay_seconds", "max_workers", "sources", "youthside_slugs", "kockariyerim_companies",
        "hirex_orgs", "hrpeak_sites", "watchers", "seed_demo_data", "relevance", "linkedin",
        "kariyernet",
    ),
    "sources": tuple(DEFAULT_SOURCES),
    "delay_seconds": ("min", "max"),
    "relevance": ("enabled", "threshold", "positive", "negative", "ignore"),
    "linkedin": (
        "max_searches_per_run", "search_delay_seconds", "cooldown_hours",
        "posted_within_days", "expire_unseen_days", "searches",
    ),
    "kariyernet": ("max_searches_per_run", "cooldown_hours", "expire_unseen_days", "searches"),
}  # fmt: skip

# Settings that no longer do anything; an older config.yaml may still have them.
_RETIRED_KEYS = frozenset({"reminders"})


def _unknown_key_warnings(data: dict) -> tuple[str, ...]:
    warnings = []
    for section, known in _KNOWN_KEYS.items():
        values = data.get(section) if section else data
        for key in values if isinstance(values, dict) else ():
            if key in known or (not section and key in _RETIRED_KEYS):
                continue
            name = f"{section}.{key}" if section else str(key)
            close = difflib.get_close_matches(str(key), known, n=1)
            hint = f" ({close[0]} mi demek istedin?)" if close else ""
            warnings.append(f"config.yaml: {name} diye bir ayar yok, yok sayıldı{hint}.")
    return tuple(warnings)


def _mapping_list(data: dict, key: str, default: list[dict]) -> list[dict]:
    value = data.get(key, default)
    if not isinstance(value, list):
        raise ValueError(f"{key} must be a list")
    return list(value)


def _yaml_settings(data: dict, default: Config) -> dict:
    """Config fields from config.yaml; missing keys keep their default."""
    delay = _mapping(data, "delay_seconds")
    sources = {str(k): v for k, v in _mapping(data, "sources").items()}
    settings = {
        name: _str_list(data, name, getattr(default, name))
        for name in (
            "keywords",
            "cities",
            "youthside_slugs",
            "kockariyerim_companies",
            "hirex_orgs",
            "hrpeak_sites",
        )
    }
    return {
        **settings,
        "watchers": _mapping_list(data, "watchers", default.watchers),
        "db_path": _resolve_path(str(data.get("db_path", "data/internhunt.db"))),
        "catch_up_hours": _number(data, "catch_up_hours", default.catch_up_hours, int),
        "host": str(data.get("host", default.host)),
        "port": _number(data, "port", default.port, int),
        "delay_min": _number(delay, "min", default.delay_min, float, "delay_seconds"),
        "delay_max": _number(delay, "max", default.delay_max, float, "delay_seconds"),
        "max_workers": _number(data, "max_workers", default.max_workers, int),
        "sources": {
            sid: _flag(sources, sid, enabled, "sources")
            for sid, enabled in DEFAULT_SOURCES.items()
        },
        "seed_demo_data": _flag(data, "seed_demo_data", default.seed_demo_data),
        "relevance": RelevanceRules.from_config(data.get("relevance")),
        "linkedin": _linkedin_settings(_mapping(data, "linkedin")),
        "kariyernet": _kariyernet_settings(_mapping(data, "kariyernet")),
        "warnings": _unknown_key_warnings(data),
        "unlisted_sources": tuple(
            sid for sid, enabled in DEFAULT_SOURCES.items() if sid not in sources and not enabled
        )
        if sources
        else (),
    }


def _env_settings() -> dict:
    """Config fields set through INTERNHUNT_* variables (only the ones present)."""
    db_path = _env("INTERNHUNT_DB_PATH")
    settings = {
        "db_path": _resolve_path(db_path) if db_path else None,
        "catch_up_hours": _env_int("INTERNHUNT_CATCH_UP_HOURS"),
        "host": _env("INTERNHUNT_HOST"),
        "port": _env_int("INTERNHUNT_PORT"),
        "delay_min": _env_float("INTERNHUNT_DELAY_MIN"),
        "delay_max": _env_float("INTERNHUNT_DELAY_MAX"),
        "max_workers": _env_int("INTERNHUNT_MAX_WORKERS"),
        "keywords": _env_list("INTERNHUNT_KEYWORDS"),
        "cities": _env_list("INTERNHUNT_CITIES"),
        "auth_password": _env("INTERNHUNT_AUTH_PASSWORD"),
        "seed_demo_data": _env_bool("INTERNHUNT_SEED_DEMO_DATA"),
    }
    return {name: value for name, value in settings.items() if value is not None}


def _validate(cfg: Config) -> None:
    if cfg.catch_up_hours < 0:
        raise ValueError("catch_up_hours must be >= 0")
    if not 1 <= cfg.port <= 65535:
        raise ValueError(f"port must be in 1..65535, got {cfg.port}")
    if cfg.delay_min < 0 or cfg.delay_max < 0:
        raise ValueError("delay_seconds values must be >= 0")
    if cfg.delay_min > cfg.delay_max:
        raise ValueError(
            f"delay_seconds.min ({cfg.delay_min}) > delay_seconds.max ({cfg.delay_max})"
        )
    if cfg.max_workers < 1:
        raise ValueError(f"max_workers must be >= 1, got {cfg.max_workers}")


def load_config(path: Path | str | None = None) -> Config:
    """Load configuration. `path=None` uses INTERNHUNT_CONFIG, then <root>/config.yaml.

    A missing default config.yaml is fine (defaults are used); an explicitly
    requested file that does not exist raises FileNotFoundError. A mistake in the
    file raises ConfigError, a bad environment variable a plain ValueError.
    """
    if path is None:
        path = _env("INTERNHUNT_CONFIG")
    if path is not None:
        path = Path(path).expanduser()
    elif (default_file := runtime_dir() / "config.yaml").is_file():
        path = default_file

    default = default_config()
    try:
        data = _read_yaml(path) if path is not None else {}
        settings = _yaml_settings(data, default)
        _validate(replace(default, **settings))
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    cfg = replace(default, **{**settings, **_env_settings()}, config_path=path)
    _validate(cfg)
    return cfg
