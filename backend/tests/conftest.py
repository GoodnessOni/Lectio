from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import load_settings
from app.main import create_app
from tests.audio_gen import transcode, write_jpeg, write_png, write_wav
from tests.fakes import ScriptedProvider


# The whole suite can run against PostgreSQL by setting LECTIO_TEST_BACKEND=postgres. It uses
# LECTIO_TEST_DATABASE_URL when given, otherwise a throwaway local server from pixeltable-pgserver.
# Each test gets its own schema, so tests stay independent.
POSTGRES_MODE = os.environ.get("LECTIO_TEST_BACKEND", "").lower() == "postgres"


@pytest.fixture(scope="session")
def _pg_base_url(tmp_path_factory):
    if not POSTGRES_MODE:
        yield None
        return
    url = os.environ.get("LECTIO_TEST_DATABASE_URL")
    if url:
        yield url
        return
    import pixeltable_pgserver

    server = pixeltable_pgserver.get_server(tmp_path_factory.mktemp("pg"), cleanup_mode="stop")
    yield server.get_uri()
    server.cleanup()


@pytest.fixture
def pg_url(_pg_base_url):
    """A connection string whose search_path is a fresh schema, or None in SQLite mode."""
    if _pg_base_url is None:
        yield None
        return
    import psycopg
    from urllib.parse import quote
    from app.ids import new_id

    schema = new_id("t").lower()
    with psycopg.connect(_pg_base_url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
    joiner = "&" if "?" in _pg_base_url else "?"
    yield f"{_pg_base_url}{joiner}options={quote('-csearch_path=' + schema)}"
    with psycopg.connect(_pg_base_url, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.fixture
def fake_supabase(monkeypatch):
    """An in-memory Supabase Storage. Any store built while this fixture is active talks to it."""
    from app import storage
    from tests.fake_supabase import FakeSupabaseStorage

    fake = FakeSupabaseStorage()
    monkeypatch.setattr(storage, "TEST_TRANSPORT", fake.transport)
    from app import auth

    monkeypatch.setattr(auth, "TEST_TRANSPORT", fake.transport)
    return fake


def use_supabase_env(monkeypatch, fake) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://example-project.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", fake.key)
    monkeypatch.setenv("SUPABASE_BUCKET", "lectio-media")


@pytest.fixture
def stored_names(request):
    """Names of every stored media file, whichever store the app is using."""
    def read(app) -> list[str]:
        media = app.state.media
        if media.kind == "local":
            return sorted(p.name for p in media.root.rglob("*") if p.is_file())
        return [name.split("/")[-1] for name in request.getfixturevalue("fake_supabase").names()]

    return read


@pytest.fixture
def tmp_settings(tmp_path, monkeypatch, pg_url, request):
    data_dir = tmp_path / "data"
    reader_dir = tmp_path / "offline-reader"
    # Do not inherit a real key if one is later present in the environment.
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("LECTIO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LECTIO_OFFLINE_READER_DIR", str(reader_dir))
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173")
    # The older tests send only the class invitation and expect it to publish. Role tests use
    # the strict_client fixture, which keeps the production default (member).
    monkeypatch.setenv("LECTIO_LEGACY_INVITE_ROLE", "owner")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for name in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_BUCKET"):
        monkeypatch.delenv(name, raising=False)
    if pg_url:
        # Hosted mode: PostgreSQL for data and (fake) Supabase Storage for media.
        monkeypatch.setenv("DATABASE_URL", pg_url)
        use_supabase_env(monkeypatch, request.getfixturevalue("fake_supabase"))
    settings = load_settings(data_dir=data_dir)
    # Frozen dataclass: load_settings already used env for reader dir.
    return settings


@pytest.fixture
def provider():
    return ScriptedProvider()


@pytest.fixture
def app(tmp_settings, provider):
    return create_app(settings=tmp_settings, provider=provider, worker_mode="sync")


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def strict_client(tmp_settings, provider):
    """Production role defaults: an invitation alone is only a member."""
    import dataclasses

    strict = dataclasses.replace(tmp_settings, legacy_invite_role="member")
    app = create_app(settings=strict, provider=provider, worker_mode="sync")
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def audio_dir(tmp_path):
    folder = tmp_path / "audio"
    folder.mkdir()
    clean = write_wav(folder / "clean.wav", duration=2.4, kind="clean")
    noisy = write_wav(folder / "noisy.wav", duration=1.2, kind="noisy")
    clipped = write_wav(folder / "clipped.wav", duration=2.0, kind="clipped")
    return {"clean": clean, "noisy": noisy, "clipped": clipped, "folder": folder}


def create_class(client, name="Goodness") -> dict:
    response = client.post(
        "/v1/classes",
        json={"courseCode": "MEE 301", "title": "Fluid Mechanics", "createdByDisplayName": name},
    )
    assert response.status_code == 201, response.text
    return response.json()["class"]


def auth_headers(token: str) -> dict:
    return {"X-Invite-Token": token}


def member_headers(token: str) -> dict:
    return {"X-Member-Token": token}


def create_class_full(client, name="Owner") -> dict:
    """Returns the whole create response: class, member (with token) and subject."""
    response = client.post(
        "/v1/classes",
        json={"courseCode": "MEE 301", "title": "Fluid Mechanics", "createdByDisplayName": name},
    )
    assert response.status_code == 201, response.text
    return response.json()


def join(client, invite: str, name: str):
    return client.post("/v1/classes/join", json={"inviteToken": invite, "displayName": name})


def make_lecture(client, token: str, class_id: str) -> dict:
    response = client.post(
        f"/v1/classes/{class_id}/lectures",
        headers=auth_headers(token),
        json={"title": "Week 3: Bernoulli's Equation", "lectureDate": "2026-11-09"},
    )
    assert response.status_code == 201, response.text
    return response.json()["lecture"]


def upload_recording(client, token: str, lecture_id: str, path: Path, uploaded_by="Goodness"):
    with path.open("rb") as handle:
        response = client.post(
            f"/v1/lectures/{lecture_id}/recordings",
            headers=auth_headers(token),
            files={"file": (path.name, handle, "application/octet-stream")},
            data={"uploadedBy": uploaded_by},
        )
    return response


def pytest_configure(config):
    config.addinivalue_line("markers", "sqlite_only: builds an old SQLite file by hand, so it is skipped in Postgres mode")


def pytest_collection_modifyitems(config, items):
    if not POSTGRES_MODE:
        return
    skip = pytest.mark.skip(reason="needs a hand built SQLite file")
    for item in items:
        if "sqlite_only" in item.keywords:
            item.add_marker(skip)
