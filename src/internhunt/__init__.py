"""InternHunt — personal internship finder (scrapes, stores, and serves listings)."""

from importlib.metadata import PackageNotFoundError, version

try:
    # pyproject.toml is the only place with the number (internhunt.spec bundles it).
    __version__ = version("internhunt")
except PackageNotFoundError:  # run from a source folder that was never installed
    __version__ = "?"
