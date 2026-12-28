"""Shared fixtures: isolated config + app + client per test."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from internhunt.app import create_app
from internhunt.config import Config, default_config


@pytest.fixture(autouse=True)
def clean_internhunt_env(monkeypatch):
    """Tests must not see the developer's real INTERNHUNT_* environment variables."""
    for key in list(os.environ):
        if key.startswith("INTERNHUNT_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def no_real_scrape_subprocess(monkeypatch):
    """Never launch the real CLI from tests.

    The subprocess would load config.yaml and open the developer's real
    database (and could scrape live sites into it). Tests that care about the
    spawn monkeypatch it again themselves. The fake returns a PID that is alive,
    so the run it "started" is not reaped as orphaned.
    """
    monkeypatch.setattr(
        "internhunt.scrape.spawn_scrape_process",
        lambda run_id, triggered_by="manual": os.getpid(),
    )


@pytest.fixture
def config(tmp_path) -> Config:
    return replace(
        default_config(),
        db_path=tmp_path / "test.db",
        seed_demo_data=True,
        config_path=None,
    )


@pytest.fixture
def app(config: Config):
    return create_app(config)


@pytest.fixture
def client(app):
    # The context manager runs the lifespan: schema creation + demo seeding.
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client
