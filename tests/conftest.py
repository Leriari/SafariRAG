"""Shared fixtures: a seeded SQLite template DB, copied per test so tests can mutate freely."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.models import Base, Tenant
from app.seed import seed_all

TODAY = date(2026, 11, 8)


def make_settings(db_url: str, data_dir: Path, **overrides) -> Settings:
    base = dict(
        database_url=db_url,
        data_dir=str(data_dir),
        anthropic_api_key="",
        whatsapp_token="",
        whatsapp_app_secret="",
        whatsapp_verify_token="test-verify",
        secret_key="test-secret",
        seed_admin_email="admin@demo.ke",
        seed_admin_password="changeme",
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


@pytest.fixture(scope="session")
def seeded_template(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("template") / "seeded.db"
    url = f"sqlite:///{path}"
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    factory = make_sessionmaker(engine)
    with factory() as db:
        seed_all(db, make_settings(url, path.parent / "var"))
    engine.dispose()
    return path


@pytest.fixture
def db_url(seeded_template, tmp_path) -> str:
    target = tmp_path / "test.db"
    shutil.copy(seeded_template, target)
    return f"sqlite:///{target}"


@pytest.fixture
def settings(db_url, tmp_path) -> Settings:
    return make_settings(db_url, tmp_path / "var")


@pytest.fixture
def session_factory(db_url):
    engine = make_engine(db_url)
    yield make_sessionmaker(engine)
    engine.dispose()


@pytest.fixture
def db(session_factory):
    with session_factory() as session:
        yield session


@pytest.fixture
def tenant(db) -> Tenant:
    return db.scalar(select(Tenant).where(Tenant.name == "Demo Safaris Ltd"))


@pytest.fixture
def app(settings):
    from app.main import create_app

    application = create_app(settings)
    yield application
    application.state.engine.dispose()


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c


@pytest.fixture
def admin_client(client):
    r = client.post(
        "/login", data={"email": "admin@demo.ke", "password": "changeme"}, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    return client
