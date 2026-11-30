"""Class > Subject > Lesson, and the owner / editor / member roles."""

import pytest

import sqlite3

from app.db import SCHEMA, Database
from tests.conftest import (
    auth_headers,
    create_class_full,
    join,
    member_headers,
    upload_recording,
)


def _setup(client):
    """An owner, an editor (promoted) and a plain member, each with a personal token."""
    created = create_class_full(client, "Owner")
    cls = created["class"]
    owner = member_headers(created["member"]["memberToken"])
    invite = cls["inviteToken"]
    editor_join = join(client, invite, "Editor").json()["member"]
    member_join = join(client, invite, "Member").json()["member"]
    promoted = client.put(
        f"/v1/classes/{cls['id']}/members",
        headers=owner,
        json={"displayName": "Editor", "role": "editor"},
    )
    assert promoted.status_code == 200, promoted.text
    return {
        "class": cls,
        "subject": created["subject"],
        "owner": owner,
        "editor": member_headers(editor_join["memberToken"]),
        "member": member_headers(member_join["memberToken"]),
        "invite": invite,
    }


def _lesson(client, headers, class_id, subject_id=None, title="Week 3"):
    body = {"title": title, "lectureDate": "2026-11-09"}
    if subject_id:
        body["subjectId"] = subject_id
    return client.post(f"/v1/classes/{class_id}/lectures", headers=headers, json=body)


def test_create_class_returns_owner_token_and_first_subject(client):
    created = create_class_full(client, "Goodness")
    assert created["member"]["role"] == "owner"
    assert created["member"]["memberToken"].startswith("mem_")
    assert created["subject"]["code"] == "MEE 301"
    assert created["subject"]["title"] == "Fluid Mechanics"
    seen = client.get(
        f"/v1/classes/{created['class']['id']}",
        headers=member_headers(created["member"]["memberToken"]),
    ).json()
    assert (seen["me"]["role"], seen["me"]["displayName"]) == ("owner", "Goodness")
    assert seen["me"]["linked"] is False
    assert [s["code"] for s in seen["subjects"]] == ["MEE 301"]
    assert seen["class"]["inviteToken"] == created["class"]["inviteToken"]


def test_join_gives_member_role_and_a_personal_token(client):
    created = create_class_full(client)
    joined = join(client, created["class"]["inviteToken"], "Ada")
    assert joined.status_code == 200, joined.text
    member = joined.json()["member"]
    assert member["role"] == "member"
    assert member["memberToken"].startswith("mem_")
    me = client.get(
        f"/v1/classes/{created['class']['id']}", headers=member_headers(member["memberToken"])
    ).json()["me"]
    assert (me["role"], me["displayName"]) == ("member", "Ada")


def test_a_name_in_use_cannot_be_taken_over_with_the_invitation(client):
    created = create_class_full(client, "Owner")
    again = join(client, created["class"]["inviteToken"], "Owner")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "name_taken"
    first = join(client, created["class"]["inviteToken"], "Ada")
    second = join(client, created["class"]["inviteToken"], "Ada")
    assert first.status_code == 200
    assert second.status_code == 409


def test_member_cannot_publish_but_can_record_and_study(strict_client, audio_dir):
    client = strict_client
    team = _setup(client)
    class_id = team["class"]["id"]
    lesson = _lesson(client, team["member"], class_id).json()["lecture"]
    assert lesson["viewer"]["role"] == "member"
    uploaded = upload_recording(client, "unused", lesson["id"], audio_dir["clean"], "Someone Else")
    assert uploaded.status_code == 401  # no credentials at all
    with audio_dir["clean"].open("rb") as handle:
        recorded = client.post(
            f"/v1/lectures/{lesson['id']}/recordings",
            headers=team["member"],
            files={"file": ("clean.wav", handle, "application/octet-stream")},
            data={"uploadedBy": "Someone Else"},
        )
    assert recorded.status_code == 201, recorded.text
    # The server trusts the token, not the form field.
    assert recorded.json()["recording"]["uploadedBy"] == "Member"

    for path in ("process", "reprocess"):
        blocked = client.post(f"/v1/lectures/{lesson['id']}/{path}", headers=team["member"], json={})
        assert blocked.status_code == 403, blocked.text
        error = blocked.json()["error"]
        assert error["code"] == "forbidden"
        assert error["details"] == {"requiredRole": "editor", "yourRole": "member"}
    study = client.get(f"/v1/lectures/{lesson['id']}", headers=team["member"])
    assert study.status_code == 200
    assert study.json()["lecture"]["status"] == "draft"


def test_editor_and_owner_can_publish(strict_client, audio_dir):
    client = strict_client
    team = _setup(client)
    lesson = _lesson(client, team["member"], team["class"]["id"]).json()["lecture"]
    with audio_dir["clean"].open("rb") as handle:
        assert client.post(
            f"/v1/lectures/{lesson['id']}/recordings",
            headers=team["member"],
            files={"file": ("clean.wav", handle, "application/octet-stream")},
            data={"uploadedBy": "x"},
        ).status_code == 201
    done = client.post(f"/v1/lectures/{lesson['id']}/process", headers=team["editor"], json={})
    assert done.status_code == 202, done.text
    ready = client.get(f"/v1/lectures/{lesson['id']}", headers=team["member"]).json()["lecture"]
    assert ready["status"] == "ready"
    assert ready["viewer"]["role"] == "member"
    again = client.post(f"/v1/lectures/{lesson['id']}/reprocess", headers=team["owner"], json={})
    assert again.status_code == 202, again.text


def test_invitation_only_is_a_member_unless_the_operator_says_otherwise(strict_client):
    client = strict_client
    team = _setup(client)
    only_invite = auth_headers(team["invite"])
    seen = client.get(f"/v1/classes/{team['class']['id']}", headers=only_invite).json()
    assert seen["me"]["role"] == "member"
    assert seen["class"]["inviteToken"] is None
    lesson = _lesson(client, only_invite, team["class"]["id"]).json()["lecture"]
    blocked = client.post(f"/v1/lectures/{lesson['id']}/process", headers=only_invite, json={})
    assert blocked.status_code == 403


def test_legacy_role_setting_keeps_older_clients_working(client):
    # The default test client sets LECTIO_LEGACY_INVITE_ROLE=owner.
    created = create_class_full(client)
    seen = client.get(
        f"/v1/classes/{created['class']['id']}", headers=auth_headers(created["class"]["inviteToken"])
    ).json()
    assert seen["me"]["role"] == "owner"


def test_only_owner_changes_roles_and_owner_role_is_fixed(strict_client):
    client = strict_client
    team = _setup(client)
    url = f"/v1/classes/{team['class']['id']}/members"
    for who in ("editor", "member"):
        denied = client.put(url, headers=team[who], json={"displayName": "Member", "role": "editor"})
        assert denied.status_code == 403
    bad_role = client.put(url, headers=team["owner"], json={"displayName": "Member", "role": "owner"})
    assert bad_role.status_code == 400
    on_owner = client.put(url, headers=team["owner"], json={"displayName": "Owner", "role": "member"})
    assert on_owner.status_code == 400
    missing = client.put(url, headers=team["owner"], json={"displayName": "Nobody", "role": "editor"})
    assert missing.status_code == 404
    demote = client.put(url, headers=team["owner"], json={"displayName": "Editor", "role": "member"})
    assert demote.json()["member"]["role"] == "member"


def test_member_list_is_for_editors_and_owner(strict_client):
    client = strict_client
    team = _setup(client)
    url = f"/v1/classes/{team['class']['id']}/members"
    assert client.get(url, headers=team["member"]).status_code == 403
    listed = client.get(url, headers=team["editor"]).json()["members"]
    assert {(m["displayName"], m["role"]) for m in listed} == {
        ("Owner", "owner"),
        ("Editor", "editor"),
        ("Member", "member"),
    }
    assert all("memberToken" not in m and "member_token" not in m for m in listed)


def test_subjects_group_lessons_and_only_editors_add_them(strict_client):
    client = strict_client
    team = _setup(client)
    class_id = team["class"]["id"]
    url = f"/v1/classes/{class_id}/subjects"
    assert client.post(url, headers=team["member"], json={"code": "MEE 305", "title": "Thermo"}).status_code == 403
    made = client.post(url, headers=team["editor"], json={"code": "MEE 305", "title": "Thermodynamics"})
    assert made.status_code == 201, made.text
    thermo = made.json()["subject"]
    lesson = _lesson(client, team["member"], class_id, thermo["id"], "Entropy").json()["lecture"]
    assert lesson["subjectId"] == thermo["id"]
    assert lesson["subjectCode"] == "MEE 305"
    assert lesson["courseCode"] == "MEE 305"
    default_lesson = _lesson(client, team["member"], class_id).json()["lecture"]
    assert default_lesson["subjectId"] == team["subject"]["id"]
    seen = client.get(f"/v1/classes/{class_id}", headers=team["member"]).json()
    counts = {s["code"]: s["lessonCount"] for s in seen["subjects"]}
    assert counts == {"MEE 301": 1, "MEE 305": 1}
    assert {row["subjectId"] for row in seen["lectures"]} == {thermo["id"], team["subject"]["id"]}


def test_lesson_cannot_use_a_subject_from_another_class(strict_client):
    client = strict_client
    mine = _setup(client)
    other = create_class_full(client, "Other")
    foreign = _lesson(
        client, mine["member"], mine["class"]["id"], other["subject"]["id"]
    )
    assert foreign.status_code == 404


def test_deleting_is_for_editors_and_the_class_for_the_owner(strict_client):
    client = strict_client
    team = _setup(client)
    class_id = team["class"]["id"]
    lesson = _lesson(client, team["member"], class_id).json()["lecture"]
    assert client.delete(f"/v1/lectures/{lesson['id']}", headers=team["member"]).status_code == 403
    assert client.delete(f"/v1/classes/{class_id}", headers=team["editor"]).status_code == 403
    assert client.delete(f"/v1/lectures/{lesson['id']}", headers=team["editor"]).status_code == 204
    assert client.delete(f"/v1/classes/{class_id}", headers=team["owner"]).status_code == 204


def test_tokens_do_not_cross_classes(strict_client):
    client = strict_client
    mine = _setup(client)
    other = _setup(client)
    lesson = _lesson(client, mine["member"], mine["class"]["id"]).json()["lecture"]
    assert client.get(f"/v1/lectures/{lesson['id']}", headers=other["owner"]).status_code == 404
    assert client.get(f"/v1/classes/{mine['class']['id']}", headers=other["owner"]).status_code == 404
    bad = client.get(f"/v1/classes/{mine['class']['id']}", headers=member_headers("mem_nope"))
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "unauthorized"


def test_cors_allows_the_member_token_header(client):
    reply = client.options(
        "/v1/classes/anything",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-member-token",
        },
    )
    assert reply.status_code == 200
    assert "x-member-token" in reply.headers["access-control-allow-headers"].lower()


# Migration of data created before roles and subjects existed.

def _old_database(path):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO schema_migrations VALUES (1, '2026-11-01T00:00:00Z')")
    conn.execute(
        "INSERT INTO classes VALUES ('cls_old','MEE 301','Fluid Mechanics','tok_old','2026-11-01T00:00:00Z')"
    )
    conn.execute("INSERT INTO members(class_id, display_name, created_at) VALUES ('cls_old','Goodness','2026-11-01T00:00:00Z')")
    conn.execute("INSERT INTO members(class_id, display_name, created_at) VALUES ('cls_old','David','2026-11-02T00:00:00Z')")
    for lecture_id in ("lec_a", "lec_b"):
        conn.execute(
            "INSERT INTO lectures(id, class_id, title, lecture_date, status, revision, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (lecture_id, "cls_old", lecture_id, "2026-11-03", "ready", 1, "2026-11-03T00:00:00Z", "2026-11-03T00:00:00Z"),
        )
    conn.commit()
    conn.close()


def test_old_database_migrates_without_losing_anything(tmp_path):
    path = tmp_path / "old.sqlite3"
    _old_database(path)
    db = Database(path)
    subjects = db.execute("SELECT * FROM subjects").fetchall()
    assert len(subjects) == 1
    assert (subjects[0]["code"], subjects[0]["title"]) == ("MEE 301", "Fluid Mechanics")
    lectures = db.execute("SELECT id, subject_id, revision, status FROM lectures ORDER BY id").fetchall()
    assert [row["subject_id"] for row in lectures] == [subjects[0]["id"]] * 2
    assert all(row["revision"] == 1 and row["status"] == "ready" for row in lectures)
    roles = {r["display_name"]: r["role"] for r in db.execute("SELECT * FROM members").fetchall()}
    assert roles == {"Goodness": "owner", "David": "member"}
    versions = [r["version"] for r in db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
    assert versions[:2] == [1, 2]
    db.close()
    # Opening it again changes nothing.
    again = Database(path)
    assert len(again.execute("SELECT * FROM subjects").fetchall()) == 1
    again.close()


@pytest.mark.sqlite_only
def test_migrated_members_claim_their_name_once(tmp_path, tmp_settings, provider, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    import dataclasses

    path = tmp_settings.db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    _old_database(path)
    strict = dataclasses.replace(tmp_settings, legacy_invite_role="member")
    with TestClient(create_app(settings=strict, provider=provider, worker_mode="sync")) as client:
        claimed = join(client, "tok_old", "Goodness")
        assert claimed.status_code == 200, claimed.text
        member = claimed.json()["member"]
        assert member["role"] == "owner"
        assert member["claimedExistingName"] is True
        assert join(client, "tok_old", "Goodness").status_code == 409
        seen = client.get("/v1/classes/cls_old", headers=member_headers(member["memberToken"])).json()
        assert seen["me"]["role"] == "owner"
        assert len(seen["lectures"]) == 2
        assert seen["lectures"][0]["subjectId"] == seen["subjects"][0]["id"]
        # An old client with only the invitation is a member, and can still read.
        old = client.get("/v1/classes/cls_old", headers=auth_headers("tok_old"))
        assert old.status_code == 200
        assert old.json()["me"]["role"] == "member"
