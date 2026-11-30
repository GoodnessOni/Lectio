"""Anyone can add recordings; Lectio keeps the clearest few and guards storage."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import auth_headers, create_class, make_lecture, upload_recording


@pytest.fixture
def make_client(tmp_settings, provider):
    opened = []

    def build(**overrides):
        settings = dataclasses.replace(tmp_settings, **overrides)
        client = TestClient(create_app(settings=settings, provider=provider, worker_mode="sync"))
        client.__enter__()
        opened.append(client)
        return client

    yield build
    for client in opened:
        client.__exit__(None, None, None)


def _lecture(client):
    created = create_class(client)
    token = created["inviteToken"]
    return token, make_lecture(client, token, created["id"])


def _fetch(client, token, lecture_id):
    return client.get(f"/v1/lectures/{lecture_id}", headers=auth_headers(token)).json()["lecture"]


def _recording_assets(client) -> int:
    return client.app.state.db.execute("SELECT COUNT(*) AS n FROM assets WHERE kind = 'recording'").fetchone()["n"]


def _five(client, token, lecture_id, audio_dir):
    names = ["Ada", "Bola", "Chidi", "Dayo", "Efe"]
    kinds = ["clean", "noisy", "clipped", "noisy", "clipped"]
    return [upload_recording(client, token, lecture_id, audio_dir[kind], who).json()["recording"]["id"] for who, kind in zip(names, kinds)]


def test_the_clearest_are_kept_and_the_rest_removed_after_publish(make_client, audio_dir, stored_names):
    client = make_client(keep_recordings=2, recording_grace_min=0)
    token, lecture = _lecture(client)
    ids = _five(client, token, lecture["id"], audio_dir)
    assert len(stored_names(client.app)) == 5
    before = len(stored_names(client.app))
    # Processing adds one cleaned copy of the pick next to the recordings.
    assert client.post(f"/v1/lectures/{lecture['id']}/process", headers=auth_headers(token), json={}).status_code == 202
    before += 1
    shown = _fetch(client, token, lecture["id"])
    assert shown["status"] == "ready"
    pick = shown["selection"]["recordingId"]
    assert pick == ids[0]  # the clean one
    assert len(shown["recordings"]) == 2 and pick in {r["id"] for r in shown["recordings"]}
    assert len(shown["retiredRecordings"]) == 3
    assert {r["contribution"] for r in shown["retiredRecordings"]} == {"compared"}
    assert {r["uploadedBy"] for r in shown["retiredRecordings"]} <= {"Ada", "Bola", "Chidi", "Dayo", "Efe"}
    used = [r for r in shown["recordings"] if r["contribution"] == "used"]
    assert [r["id"] for r in used] == [pick]
    assert _recording_assets(client) == 2
    assert len(stored_names(client.app)) == before - 3
    gone = next(r for r in shown["retiredRecordings"])
    assert client.get(f"/v1/media/{ids[ids.index(gone['id'])]}", headers=auth_headers(token)).status_code == 404
    # The published recording still plays.
    audio_url = next(r for r in shown["recordings"] if r["id"] == pick)["audioUrl"]
    assert client.get(audio_url, headers=auth_headers(token)).status_code == 200


def test_nothing_is_removed_inside_the_grace_window(make_client, audio_dir, stored_names):
    client = make_client(keep_recordings=2, recording_grace_min=60)
    token, lecture = _lecture(client)
    _five(client, token, lecture["id"], audio_dir)
    client.post(f"/v1/lectures/{lecture['id']}/process", headers=auth_headers(token), json={})
    shown = _fetch(client, token, lecture["id"])
    assert len(shown["recordings"]) == 5 and shown["retiredRecordings"] == []
    assert _recording_assets(client) == 5
    # The grace window passes.
    client.app.state.db.execute("UPDATE recordings SET discard_after = '2020-01-01T00:00:00Z' WHERE discard_after IS NOT NULL")
    shown = _fetch(client, token, lecture["id"])
    assert len(shown["recordings"]) == 2 and len(shown["retiredRecordings"]) == 3
    assert _recording_assets(client) == 2


def test_a_student_can_choose_another_recording_during_the_grace_window(make_client, audio_dir):
    client = make_client(keep_recordings=1, recording_grace_min=60)
    token, lecture = _lecture(client)
    ids = _five(client, token, lecture["id"], audio_dir)
    client.post(f"/v1/lectures/{lecture['id']}/process", headers=auth_headers(token), json={})
    _fetch(client, token, lecture["id"])
    again = client.post(f"/v1/lectures/{lecture['id']}/reprocess", headers=auth_headers(token), json={"recordingId": ids[1]})
    assert again.status_code == 202, again.text
    shown = _fetch(client, token, lecture["id"])
    assert shown["selection"]["recordingId"] == ids[1]


def test_the_published_pick_is_never_removed_even_if_not_the_clearest(make_client, audio_dir):
    client = make_client(keep_recordings=1, recording_grace_min=0)
    token, lecture = _lecture(client)
    ids = _five(client, token, lecture["id"], audio_dir)
    client.post(f"/v1/lectures/{lecture['id']}/process", headers=auth_headers(token), json={"recordingId": ids[1]})
    shown = _fetch(client, token, lecture["id"])
    assert ids[1] in [r["id"] for r in shown["recordings"]]
    assert shown["selection"]["recordingId"] == ids[1]
    assert client.get(next(r for r in shown["recordings"] if r["id"] == ids[1])["audioUrl"], headers=auth_headers(token)).status_code == 200


def test_unpublished_lessons_keep_every_recording(make_client, audio_dir, stored_names):
    client = make_client(keep_recordings=1, recording_grace_min=0)
    token, lecture = _lecture(client)
    _five(client, token, lecture["id"], audio_dir)
    shown = _fetch(client, token, lecture["id"])
    assert len(shown["recordings"]) == 5 and _recording_assets(client) == 5


def test_keep_setting_defaults_to_three(tmp_settings):
    assert tmp_settings.keep_recordings == 3


def test_per_lecture_storage_cap(make_client, audio_dir):
    size = audio_dir["clean"].stat().st_size
    client = make_client(lecture_storage_bytes=int(size * 2.5))
    token, lecture = _lecture(client)
    assert upload_recording(client, token, lecture["id"], audio_dir["clean"]).status_code == 201
    assert upload_recording(client, token, lecture["id"], audio_dir["clean"]).status_code == 201
    full = upload_recording(client, token, lecture["id"], audio_dir["clean"])
    assert full.status_code == 400 and full.json()["error"]["code"] == "lecture_storage_full"


def test_per_lecture_upload_rate(make_client, audio_dir):
    client = make_client(lecture_upload_rate=2)
    token, lecture = _lecture(client)
    assert upload_recording(client, token, lecture["id"], audio_dir["clean"]).status_code == 201
    assert upload_recording(client, token, lecture["id"], audio_dir["clean"]).status_code == 201
    slow = upload_recording(client, token, lecture["id"], audio_dir["clean"])
    assert slow.status_code == 429 and slow.json()["error"]["code"] == "rate_limited"
    assert int(slow.headers["Retry-After"]) >= 1


def test_open_upload_sessions_are_capped(make_client):
    client = make_client(lecture_open_uploads=3, member_open_uploads=2)
    token, lecture = _lecture(client)

    def start(name):
        return client.post(
            f"/v1/lectures/{lecture['id']}/uploads", headers=auth_headers(token),
            json={"uploadedBy": name, "fileName": "a.wav", "sizeBytes": 1000},
        )

    assert start("Ada").status_code == 201 and start("Ada").status_code == 201
    third_same = start("Ada")
    assert third_same.status_code == 409 and third_same.json()["error"]["code"] == "too_many_uploads"
    assert start("Bola").status_code == 201
    assert start("Chidi").status_code == 409
