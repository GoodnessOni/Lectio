"""Note flags, closing them, and the newer-version check used by readers and saved packs."""

import json
import zipfile
from io import BytesIO

import pytest

from tests.conftest import member_headers
from tests.test_export import install_reader
from tests.test_review import add_recording, clean_transcript, get, run
from tests.test_roles import _lesson, _setup


@pytest.fixture
def published(strict_client, audio_dir, provider):
    client = strict_client
    team = _setup(client)
    lesson = _lesson(client, team["member"], team["class"]["id"]).json()["lecture"]
    add_recording(client, team["member"], lesson["id"], audio_dir)
    provider.transcribe_plan.append(clean_transcript("one"))
    run(client, team["editor"], lesson["id"])
    done = client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={})
    assert done.status_code == 200, done.text
    note_id = done.json()["lecture"]["notes"]["sections"][0]["id"]
    return client, team, lesson, note_id


def flag(client, headers, lecture_id, note_id, reason="wrong", comment="The value looks off."):
    return client.post(
        f"/v1/lectures/{lecture_id}/flags",
        headers=headers,
        json={"noteId": note_id, "reason": reason, "comment": comment},
    )


def test_member_flags_a_published_note(published):
    client, team, lesson, note_id = published
    made = flag(client, team["member"], lesson["id"], note_id)
    assert made.status_code == 201, made.text
    body = made.json()["flag"]
    assert body["status"] == "open" and body["createdBy"] == "Member"
    assert body["noteId"] == note_id and body["revision"] == 1 and body["noteHeading"]
    assert body["reason"] == "wrong" and body["comment"] == "The value looks off."


def test_flag_input_is_checked(published):
    client, team, lesson, note_id = published
    assert flag(client, team["member"], lesson["id"], "note_nope").status_code == 404
    assert flag(client, team["member"], lesson["id"], note_id, reason="rude").status_code == 400
    long_one = flag(client, team["editor"], lesson["id"], note_id, comment="x" * 900)
    assert long_one.status_code == 201 and len(long_one.json()["flag"]["comment"]) == 500
    duplicate = flag(client, team["editor"], lesson["id"], note_id)
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "already_flagged"
    assert client.post(f"/v1/lectures/{lesson['id']}/flags", headers=team["member"], json={}).status_code == 400


def test_nothing_to_flag_before_publishing(strict_client, audio_dir, provider):
    client = strict_client
    team = _setup(client)
    lesson = _lesson(client, team["member"], team["class"]["id"]).json()["lecture"]
    refused = flag(client, team["member"], lesson["id"], "note_1")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "not_published"


def test_members_see_their_own_flags_and_editors_see_all(published):
    client, team, lesson, note_id = published
    flag(client, team["member"], lesson["id"], note_id)
    flag(client, team["owner"], lesson["id"], note_id, reason="unclear", comment="Hard to follow.")
    url = f"/v1/lectures/{lesson['id']}/flags"
    mine = client.get(url, headers=team["member"]).json()["flags"]
    assert [f["createdBy"] for f in mine] == ["Member"]
    everyone = client.get(url, headers=team["editor"]).json()["flags"]
    assert sorted(f["createdBy"] for f in everyone) == ["Member", "Owner"]
    assert client.get(url + "?status=banana", headers=team["editor"]).status_code == 400
    assert client.get(url + "?status=resolved", headers=team["editor"]).json()["flags"] == []
    editor_view = get(client, team["editor"], lesson["id"])["flags"]
    assert editor_view["open"] == 2 and editor_view["byNote"] == {note_id: 2}
    member_view = get(client, team["member"], lesson["id"])["flags"]
    assert member_view["open"] is None and member_view["byNote"] == {}
    assert [f["noteId"] for f in member_view["mine"]] == [note_id]


def test_only_editors_close_flags_and_only_once(published):
    client, team, lesson, note_id = published
    flag_id = flag(client, team["member"], lesson["id"], note_id).json()["flag"]["id"]
    url = f"/v1/lectures/{lesson['id']}/flags/{flag_id}/resolve"
    assert client.post(url, headers=team["member"], json={"outcome": "kept"}).status_code == 403
    assert client.post(url, headers=team["editor"], json={"outcome": "fixed"}).status_code == 400
    closed = client.post(url, headers=team["editor"], json={"outcome": "kept", "note": "Checked against the recording."})
    assert closed.status_code == 200, closed.text
    body = closed.json()["flag"]
    assert body["status"] == "resolved" and body["outcome"] == "kept"
    assert body["resolvedBy"] == "Editor" and body["resolutionNote"] == "Checked against the recording."
    again = client.post(url, headers=team["owner"], json={"outcome": "kept"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_resolved"
    missing = client.post(f"/v1/lectures/{lesson['id']}/flags/flg_nope/resolve", headers=team["editor"], json={"outcome": "kept"})
    assert missing.status_code == 404
    # The member sees the outcome on their own flag, and may flag the note again.
    mine = get(client, team["member"], lesson["id"])["flags"]["mine"]
    assert mine[0]["status"] == "resolved" and mine[0]["outcome"] == "kept"
    assert flag(client, team["member"], lesson["id"], note_id).status_code == 201
    assert get(client, team["editor"], lesson["id"])["flags"]["open"] == 1


def test_a_new_published_version_closes_flags_on_the_old_text(published, provider):
    client, team, lesson, note_id = published
    flag(client, team["member"], lesson["id"], note_id)
    provider.transcribe_plan.append(clean_transcript("two"))
    run(client, team["editor"], lesson["id"], reprocess=True)
    # Still open while the draft is only a draft.
    assert get(client, team["editor"], lesson["id"])["flags"]["open"] == 1
    assert client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={}).status_code == 200
    closed = client.get(f"/v1/lectures/{lesson['id']}/flags?status=resolved", headers=team["editor"]).json()["flags"]
    assert len(closed) == 1
    assert closed[0]["outcome"] == "replaced" and "revision 2" in closed[0]["resolutionNote"]
    assert get(client, team["editor"], lesson["id"])["flags"]["open"] == 0


def test_flags_stay_inside_their_class(published, strict_client):
    client, team, lesson, note_id = published
    other = _setup(client)
    assert flag(client, other["member"], lesson["id"], note_id).status_code == 404
    flag_id = flag(client, team["member"], lesson["id"], note_id).json()["flag"]["id"]
    crossed = client.post(f"/v1/lectures/{lesson['id']}/flags/{flag_id}/resolve", headers=other["owner"], json={"outcome": "kept"})
    assert crossed.status_code == 404


def test_deleting_a_lesson_removes_its_flags(published):
    client, team, lesson, note_id = published
    flag(client, team["member"], lesson["id"], note_id)
    assert client.delete(f"/v1/lectures/{lesson['id']}", headers=team["editor"]).status_code == 204
    rows = client.app.state.db.execute("SELECT COUNT(*) AS n FROM flags").fetchone()
    assert rows["n"] == 0


def test_version_check_is_public_and_tiny(published, provider):
    client, team, lesson, note_id = published
    url = f"/v1/lectures/{lesson['id']}/version"
    reply = client.get(url, headers={"Origin": "null"})
    assert reply.status_code == 200
    assert reply.json()["revision"] == 1 and reply.json()["publishedAt"]
    assert set(reply.json()) == {"lectureId", "revision", "publishedAt"}
    assert reply.headers["access-control-allow-origin"] == "*"
    assert reply.headers["cache-control"] == "no-store"
    provider.transcribe_plan.append(clean_transcript("two"))
    run(client, team["editor"], lesson["id"], reprocess=True)
    assert client.get(url).json()["revision"] == 1  # a draft is not a new version
    client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={})
    assert client.get(url).json()["revision"] == 2
    assert client.get("/v1/lectures/lec_unknown/version").status_code == 404


def test_study_pack_carries_its_version_and_nothing_private(published, tmp_settings):
    client, team, lesson, note_id = published
    install_reader(client.app.state.settings)
    flag(client, team["member"], lesson["id"], note_id)
    pack = client.get(f"/v1/lectures/{lesson['id']}/export", headers=team["member"])
    assert pack.status_code == 200, pack.text
    manifest = json.loads(zipfile.ZipFile(BytesIO(pack.content)).read("manifest.json"))
    assert manifest["pack"]["revision"] == 1
    assert manifest["pack"]["publishedAt"] and manifest["pack"]["builtAt"]
    assert manifest["pack"]["versionCheckUrl"] == f"http://testserver/v1/lectures/{lesson['id']}/version"
    assert manifest["viewer"] is None and manifest["review"] is None and manifest["flags"] is None
    assert manifest["markers"] == []
    text = pack.content.decode("latin-1")
    assert "mem_" not in text and "tok_" not in text


def test_public_url_setting_wins_for_the_pack(strict_client, audio_dir, provider, tmp_settings):
    import dataclasses

    from fastapi.testclient import TestClient

    from app.main import create_app

    settings = dataclasses.replace(tmp_settings, legacy_invite_role="member", public_url="https://lectio.example")
    with TestClient(create_app(settings=settings, provider=provider, worker_mode="sync")) as client:
        install_reader(settings)
        team = _setup(client)
        lesson = _lesson(client, team["member"], team["class"]["id"]).json()["lecture"]
        add_recording(client, team["member"], lesson["id"], audio_dir)
        run(client, team["editor"], lesson["id"], review=False)
        pack = client.get(f"/v1/lectures/{lesson['id']}/export", headers=team["member"])
        manifest = json.loads(zipfile.ZipFile(BytesIO(pack.content)).read("manifest.json"))
        assert manifest["pack"]["versionCheckUrl"] == f"https://lectio.example/v1/lectures/{lesson['id']}/version"
