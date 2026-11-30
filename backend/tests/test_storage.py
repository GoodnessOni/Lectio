"""Media stores: local files (default) and a private Supabase Storage bucket."""

import dataclasses
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import storage
from app.config import load_settings
from app.main import create_app
from tests.conftest import auth_headers, create_class, make_lecture, upload_recording, use_supabase_env

REL = "cls_abc/ast_123.wav"


def supabase_store(fake, tmp_path, part_bytes=1024):
    return storage.SupabaseMediaStore(
        "https://example-project.supabase.co", fake.key, "lectio-media", tmp_path / "work",
        part_bytes=part_bytes, transport=fake.transport,
    )


@pytest.fixture(params=["local", "supabase"])
def store_under_test(request, tmp_path, fake_supabase):
    if request.param == "local":
        store = storage.LocalMediaStore(tmp_path / "media", tmp_path / "work")
    else:
        store = supabase_store(fake_supabase, tmp_path)
    store.ensure_ready()
    return store


def test_both_stores_round_trip_bytes_and_files(store_under_test, tmp_path):
    store = store_under_test
    store.put_bytes(REL, b"hello", "audio/wav")
    assert store.get_bytes(REL) == b"hello"
    with store.local_copy(REL) as path:
        assert Path(path).read_bytes() == b"hello"
    source = tmp_path / "upload.part"
    source.write_bytes(b"x" * 300)
    assert store.put_file("cls_abc/ast_456.png", source, "image/png") == 300
    assert not source.exists(), "the source file is consumed"
    assert store.get_bytes("cls_abc/ast_456.png") == b"x" * 300


def test_both_stores_report_a_missing_file_and_clean_up(store_under_test):
    store = store_under_test
    with pytest.raises(FileNotFoundError):
        store.get_bytes(REL)
    with pytest.raises(FileNotFoundError):
        with store.local_copy(REL):
            pass
    store.put_bytes(REL, b"a", "audio/wav")
    store.put_bytes("cls_abc/ast_999.wav", b"b", "audio/wav")
    store.put_bytes("cls_other/ast_1.wav", b"c", "audio/wav")
    store.delete(REL)
    with pytest.raises(FileNotFoundError):
        store.get_bytes(REL)
    store.delete_class("cls_abc")
    with pytest.raises(FileNotFoundError):
        store.get_bytes("cls_abc/ast_999.wav")
    assert store.get_bytes("cls_other/ast_1.wav") == b"c"
    store.delete(REL)  # deleting twice is fine


@pytest.mark.parametrize("bad", ["../etc/passwd", "/abs/path", "a/b/c", "cls/..", "cls/a b.wav", ""])
def test_both_stores_refuse_unsafe_paths(store_under_test, bad):
    with pytest.raises(ValueError):
        store_under_test.get_bytes(bad)
    with pytest.raises(ValueError):
        store_under_test.put_bytes(bad, b"x", "audio/wav")


def test_supabase_store_creates_a_private_bucket(fake_supabase, tmp_path):
    assert "lectio-media" not in fake_supabase.buckets
    store = supabase_store(fake_supabase, tmp_path)
    store.ensure_ready()
    store.ensure_ready()
    assert fake_supabase.buckets == {"lectio-media": False}


def test_a_file_over_the_object_limit_is_stored_in_parts_and_read_back_whole(fake_supabase, tmp_path):
    fake_supabase.object_limit = 1000
    store = supabase_store(fake_supabase, tmp_path, part_bytes=1000)
    store.ensure_ready()
    data = bytes(range(256)) * 12  # 3072 bytes, four parts
    source = tmp_path / "big.part"
    source.write_bytes(data)
    assert store.put_file(REL, source, "audio/wav") == len(data)
    assert fake_supabase.names() == [f"{REL}.p0000", f"{REL}.p0001", f"{REL}.p0002", f"{REL}.p0003"]
    assert store.get_bytes(REL) == data
    with store.local_copy(REL) as path:
        assert Path(path).read_bytes() == data
    assert not Path(path).exists(), "the temporary copy is removed"
    store.put_bytes("cls_abc/ast_7.wav", data, "audio/wav")
    store.delete(REL)
    assert fake_supabase.names() == [f"cls_abc/ast_7.wav.p000{i}" for i in range(4)]


def test_a_failed_part_upload_leaves_nothing_behind(fake_supabase, tmp_path):
    fake_supabase.object_limit = 500
    store = supabase_store(fake_supabase, tmp_path, part_bytes=1000)  # parts are bigger than the limit
    store.ensure_ready()
    source = tmp_path / "big.part"
    source.write_bytes(b"z" * 2500)
    with pytest.raises(storage.StorageError):
        store.put_file(REL, source, "audio/wav")
    assert fake_supabase.names() == []


def test_a_wrong_key_or_an_outage_is_a_storage_error_without_secrets(fake_supabase, tmp_path):
    store = storage.SupabaseMediaStore(
        "https://example-project.supabase.co", "wrong-key", "lectio-media", tmp_path / "w", transport=fake_supabase.transport
    )
    with pytest.raises(storage.StorageError) as caught:
        store.put_bytes(REL, b"x", "audio/wav")
    assert "wrong-key" not in str(caught.value) and "401" in str(caught.value)
    fake_supabase.fail_with = 503
    ok = supabase_store(fake_supabase, tmp_path)
    with pytest.raises(storage.StorageError):
        ok.get_bytes(REL)


def test_settings_pick_the_media_store(tmp_settings, monkeypatch):
    for name in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert load_settings(tmp_settings.data_dir).storage_backend == "local"
    monkeypatch.setenv("SUPABASE_URL", "https://example-project.supabase.co/")
    with pytest.raises(RuntimeError, match="both SUPABASE_URL"):
        load_settings(tmp_settings.data_dir)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb-secret-value")
    chosen = load_settings(tmp_settings.data_dir)
    assert chosen.storage_backend == "supabase" and chosen.supabase_url == "https://example-project.supabase.co"
    assert chosen.supabase_bucket == "lectio-media"
    assert "sb-secret-value" not in repr(chosen)
    monkeypatch.setenv("SUPABASE_URL", "ftp://nope")
    with pytest.raises(RuntimeError):
        load_settings(tmp_settings.data_dir)


def test_the_app_keeps_media_in_supabase_while_data_stays_in_sqlite(tmp_settings, provider, monkeypatch, audio_dir, fake_supabase):
    """The two switches are independent: SQLite for data, a Supabase bucket for files."""
    if tmp_settings.database_backend != "sqlite":
        pytest.skip("this case is about the SQLite data path")
    use_supabase_env(monkeypatch, fake_supabase)
    settings = dataclasses.replace(
        load_settings(tmp_settings.data_dir), legacy_invite_role="owner"
    )
    app = create_app(settings=settings, provider=provider, worker_mode="sync")
    with TestClient(app) as client:
        created = create_class(client)
        lecture = make_lecture(client, created["inviteToken"], created["id"])
        reply = upload_recording(client, created["inviteToken"], lecture["id"], audio_dir["clean"])
        assert reply.status_code == 201, reply.text
        asset_id = reply.json()["recording"]["audioAssetId"]
        assert any(asset_id in name for name in fake_supabase.names())
        assert not any(Path(settings.media_dir).rglob("*.wav")), "nothing is kept on the local disk"
        served = client.get(f"/v1/media/{asset_id}", headers=auth_headers(created["inviteToken"]))
        assert served.status_code == 200 and served.headers["content-type"].startswith("audio/")
        assert served.content[:4] == b"RIFF"
        # The bucket is private: the API checks the class token before serving a file.
        assert client.get(f"/v1/media/{asset_id}").status_code == 401
        done = client.post(f"/v1/lectures/{lecture['id']}/process", headers=auth_headers(created["inviteToken"]))
        assert done.status_code == 202
        ready = client.get(f"/v1/lectures/{lecture['id']}", headers=auth_headers(created["inviteToken"])).json()["lecture"]
        assert ready["status"] == "ready"
        assert ready["cleanup"]["applied"] is True
        cleaned = ready["cleanup"]["cleanedAudioAssetId"]
        assert any(cleaned in name for name in fake_supabase.names())
        exported = client.get(f"/v1/lectures/{lecture['id']}/export", headers=auth_headers(created["inviteToken"]))
        assert exported.status_code in (200, 409)  # 409 only if the offline reader is not installed here
        # Deleting the class removes its files from the bucket.
        owner = client.get(f"/v1/classes/{created['id']}", headers=auth_headers(created["inviteToken"]))
        assert owner.status_code == 200
        removed = client.delete(f"/v1/lectures/{lecture['id']}", headers=auth_headers(created["inviteToken"]))
        assert removed.status_code == 204
        assert fake_supabase.names() == []


def test_a_storage_outage_answers_503_and_never_loses_the_database_row(tmp_settings, provider, monkeypatch, audio_dir, fake_supabase):
    if tmp_settings.database_backend != "sqlite":
        pytest.skip("covered by the SQLite run")
    use_supabase_env(monkeypatch, fake_supabase)
    settings = dataclasses.replace(load_settings(tmp_settings.data_dir), legacy_invite_role="owner")
    with TestClient(create_app(settings=settings, provider=provider, worker_mode="sync")) as client:
        created = create_class(client)
        lecture = make_lecture(client, created["inviteToken"], created["id"])
        fake_supabase.fail_with = 503
        reply = upload_recording(client, created["inviteToken"], lecture["id"], audio_dir["clean"])
        assert reply.status_code == 503
        assert reply.json()["error"]["code"] == "storage_unavailable" and reply.json()["error"]["retryable"] is True
        fake_supabase.fail_with = None
        again = upload_recording(client, created["inviteToken"], lecture["id"], audio_dir["clean"])
        assert again.status_code == 201
        listed = client.get(f"/v1/lectures/{lecture['id']}", headers=auth_headers(created["inviteToken"])).json()["lecture"]
        assert len(listed["recordings"]) == 1
