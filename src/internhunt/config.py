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

import json
import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from internhunt.relevance import RelevanceRules
from internhunt.sources import DEFAULT_SOURCES

PACKAGE_DIR = Path(__file__).resolve().parent

DEFAULT_KEYWORDS: list[str] = [
    "makine mühendisliği stajı",
    "mechanical engineering intern",
    "staj",
    "otomotiv staj",
    "üretim mühendisliği staj",
    "tasarım mühendisliği staj",
]

DEFAULT_CITIES: list[str] = ["İstanbul", "Kocaeli", "Bursa", "İzmir", "Sakarya", "Ankara"]

DEFAULT_REMINDERS: list[dict[str, str]] = [
    {
        "name": "Ulusal Staj Programı",
        "url": "https://ulusalstajprogrami.iskur.gov.tr",
        "note": "Genellikle Ocak ayında açılır; e-Devlet girişi gerektirir.",
    }
]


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
    ``max_searches_per_run`` keyword/city searches and the next run continues
    where this one stopped. After a block (429/403/999/authwall) LinkedIn is
    left alone for ``cooldown_hours``.
    """

    max_searches_per_run: int = 5
    search_delay_min: float = 8.0
    search_delay_max: float = 15.0
    cooldown_hours: float = 6.0

    def to_public_dict(self) -> dict:
        return {
            "max_searches_per_run": self.max_searches_per_run,
            "search_delay_seconds": {"min": self.search_delay_min, "max": self.search_delay_max},
            "cooldown_hours": self.cooldown_hours,
        }


def _linkedin_settings(data) -> LinkedInSettings:
    if data is None:
        return LinkedInSettings()
    if not isinstance(data, dict):
        raise ValueError("config.yaml: linkedin must be a mapping")
    default = LinkedInSettings()
    delay = data.get("search_delay_seconds") or {}
    if not isinstance(delay, dict):
        raise ValueError("config.yaml: linkedin.search_delay_seconds must be a mapping with min/max")
    settings = LinkedInSettings(
        max_searches_per_run=int(data.get("max_searches_per_run", default.max_searches_per_run)),
        search_delay_min=float(delay.get("min", default.search_delay_min)),
        search_delay_max=float(delay.get("max", default.search_delay_max)),
        cooldown_hours=float(data.get("cooldown_hours", default.cooldown_hours)),
    )
    if settings.max_searches_per_run < 1:
        raise ValueError("linkedin.max_searches_per_run must be >= 1")
    if not 0 <= settings.search_delay_min <= settings.search_delay_max:
        raise ValueError("linkedin.search_delay_seconds: need 0 <= min <= max")
    if settings.cooldown_hours < 0:
        raise ValueError("linkedin.cooldown_hours must be >= 0")
    return settings


@dataclass(frozen=True)
class Config:
    keywords: list[str]
    cities: list[str]
    reminders: list[dict]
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

    def to_public_dict(self) -> dict:
        """JSON-safe view for the API/UI: reveals only whether a password is set."""
        return {
            "keywords": self.keywords,
            "cities": self.cities,
            "reminders": self.reminders,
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
            "config_path": str(self.config_path) if self.config_path else None,
        }

    def clear_reminders_cache(self) -> "Config":
        """Return a new Config with reminders cleared (dismissed)."""
        return replace(self, reminders=[])


def default_config() -> Config:
    """Built-in defaults, ignoring config.yaml and the environment."""
    return Config(
        keywords=list(DEFAULT_KEYWORDS),
        cities=list(DEFAULT_CITIES),
        reminders=[dict(r) for r in DEFAULT_REMINDERS],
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
    return int(raw) if raw is not None else None


def _env_float(name: str) -> float | None:
    raw = _env(name)
    return float(raw) if raw is not None else None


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


def _str_list(value, fallback: list[str]) -> list[str]:
    if value is None:
        return list(fallback)
    if not isinstance(value, list):
        raise ValueError(f"expected a list of strings, got {type(value).__name__}")
    result = [str(item).strip() for item in value if str(item).strip()]
    return result or list(fallback)


def _resolve_path(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = runtime_dir() / path
    return path


def load_config(path: Path | str | None = None) -> Config:
    """Load configuration. `path=None` uses INTERNHUNT_CONFIG, then <root>/config.yaml.

    A missing default config.yaml is fine (defaults are used); an explicitly
    requested file that does not exist raises FileNotFoundError.
    """
    if path is None:
        env_path = _env("INTERNHUNT_CONFIG")
        if env_path:
            path = Path(env_path).expanduser()
        else:
            candidate = runtime_dir() / "config.yaml"
            path = candidate if candidate.is_file() else None
    else:
        path = Path(path)

    data: dict = {}
    if path is not None:
        if not path.is_file():
            raise FileNotFoundError(f"config file not found: {path}")
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            raise ValueError(f"{path}: top level of config.yaml must be a mapping")
        data = loaded

    cfg = default_config()

    keywords = _str_list(data.get("keywords"), cfg.keywords)
    cities = _str_list(data.get("cities"), cfg.cities)
    reminders = data.get("reminders", cfg.reminders)
    if not isinstance(reminders, list):
        raise ValueError("config.yaml: reminders must be a list")
    youthside_slugs = _str_list(data.get("youthside_slugs"), cfg.youthside_slugs)
    kockariyerim_companies = _str_list(data.get("kockariyerim_companies"), cfg.kockariyerim_companies)
    hirex_orgs = _str_list(data.get("hirex_orgs"), cfg.hirex_orgs)
    hrpeak_sites = _str_list(data.get("hrpeak_sites"), cfg.hrpeak_sites)
    watchers = data.get("watchers", cfg.watchers)
    if not isinstance(watchers, list):
        raise ValueError("config.yaml: watchers must be a list")

    db_path = _resolve_path(data.get("db_path", "data/internhunt.db"))
    catch_up_hours = int(data.get("catch_up_hours", cfg.catch_up_hours))
    host = str(data.get("host", cfg.host))
    port = int(data.get("port", cfg.port))

    delay = data.get("delay_seconds") or {}
    if not isinstance(delay, dict):
        raise ValueError("config.yaml: delay_seconds must be a mapping with min/max")
    delay_min = float(delay.get("min", cfg.delay_min))
    delay_max = float(delay.get("max", cfg.delay_max))
    max_workers = int(data.get("max_workers", cfg.max_workers))

    sources = dict(DEFAULT_SOURCES)
    yaml_sources = data.get("sources")
    if yaml_sources is not None:
        if not isinstance(yaml_sources, dict):
            raise ValueError("config.yaml: sources must be a mapping of id -> bool")
        sources.update({str(k): bool(v) for k, v in yaml_sources.items()})

    seed_demo_data = bool(data.get("seed_demo_data", cfg.seed_demo_data))
    relevance = RelevanceRules.from_config(data.get("relevance"))
    linkedin = _linkedin_settings(data.get("linkedin"))

    # --- environment overrides (highest precedence) ---
    if (value := _env("INTERNHUNT_DB_PATH")) is not None:
        db_path = _resolve_path(value)
    if (value := _env_int("INTERNHUNT_CATCH_UP_HOURS")) is not None:
        catch_up_hours = value
    if (value := _env("INTERNHUNT_HOST")) is not None:
        host = value
    if (value := _env_int("INTERNHUNT_PORT")) is not None:
        port = value
    if (value := _env_float("INTERNHUNT_DELAY_MIN")) is not None:
        delay_min = value
    if (value := _env_float("INTERNHUNT_DELAY_MAX")) is not None:
        delay_max = value
    if (value := _env_int("INTERNHUNT_MAX_WORKERS")) is not None:
        max_workers = value
    if (value := _env_list("INTERNHUNT_KEYWORDS")) is not None:
        keywords = value
    if (value := _env_list("INTERNHUNT_CITIES")) is not None:
        cities = value
    if (value := _env("INTERNHUNT_AUTH_PASSWORD")) is not None:
        cfg = replace(cfg, auth_password=value)
    if (value := _env_bool("INTERNHUNT_SEED_DEMO_DATA")) is not None:
        seed_demo_data = value

    # --- validation ---
    if catch_up_hours < 0:
        raise ValueError("catch_up_hours must be >= 0")
    if not 1 <= port <= 65535:
        raise ValueError(f"port must be in 1..65535, got {port}")
    if delay_min < 0 or delay_max < 0:
        raise ValueError("delay_seconds values must be >= 0")
    if delay_min > delay_max:
        raise ValueError(f"delay_seconds.min ({delay_min}) > delay_seconds.max ({delay_max})")
    if max_workers < 1:
        raise ValueError(f"max_workers must be >= 1, got {max_workers}")

    return replace(
        cfg,
        keywords=keywords,
        cities=cities,
        reminders=list(reminders),
        db_path=db_path,
        catch_up_hours=catch_up_hours,
        host=host,
        port=port,
        delay_min=delay_min,
        delay_max=delay_max,
        max_workers=max_workers,
        sources=sources,
        youthside_slugs=youthside_slugs,
        kockariyerim_companies=kockariyerim_companies,
        hirex_orgs=hirex_orgs,
        hrpeak_sites=hrpeak_sites,
        watchers=list(watchers),
        seed_demo_data=seed_demo_data,
        relevance=relevance,
        linkedin=linkedin,
        config_path=path,
    )
