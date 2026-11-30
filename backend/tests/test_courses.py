"""Class > Courses: a class is a student group with a name, and each course has its own weekly times."""

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app.db import SCHEMA_VERSION, Database, PostgresDatabase
from app.main import create_app
from tests.conftest import join, member_headers

STATS = {
    "code": "GET 305", "title": "Engineering Statistics and Data Analytics", "units": 3, "lecturer": "Dr. Okafor",
    "schedule": [
        {"day": "wed", "start": "10:00", "end": "12:00", "venue": "Lecture Theatre 2"},
        {"day": "mon", "start": "08:00", "end": "09:00", "venue": "Room 4"},
    ],
}


def new_class(client, **extra):
    body = {"name": "300L Systems Engineering, Class of 2029", "createdByDisplayName": "Ada", **extra}
    reply = client.post("/v1/classes", json=body)
    assert reply.status_code == 201, reply.text
    return reply.json()


def team(client):
    made = new_class(client)
    owner = member_headers(made["member"]["memberToken"])
    invite = made["class"]["inviteToken"]
    editor = join(client, invite, "Editor").json()["member"]
    plain = join(client, invite, "Plain").json()["member"]
    assert client.put(f"/v1/classes/{made['class']['id']}/members", headers=owner,
                      json={"displayName": "Editor", "role": "editor"}).status_code == 200
    return {"class": made["class"], "owner": owner, "editor": member_headers(editor["memberToken"]),
            "member": member_headers(plain["memberToken"])}


def test_a_class_has_a_name_and_no_course_code(strict_client):
    made = new_class(strict_client, level="300L", department="Systems Engineering", session="2025/2026")
    cls = made["class"]
    assert cls["name"] == "300L Systems Engineering, Class of 2029"
    assert (cls["level"], cls["department"], cls["session"]) == ("300L", "Systems Engineering", "2025/2026")
    assert made["courses"] == [] and made["subject"] is None
    assert cls["courseCode"] is None
    seen = strict_client.get(f"/v1/classes/{cls['id']}", headers=member_headers(made["member"]["memberToken"])).json()
    assert seen["class"]["name"] == cls["name"] and seen["courses"] == [] and seen["lectures"] == []


def test_a_class_needs_a_name_but_the_rest_is_optional(strict_client):
    assert strict_client.post("/v1/classes", json={"createdByDisplayName": "Ada"}).status_code == 400
    assert strict_client.post("/v1/classes", json={"name": "   ", "createdByDisplayName": "Ada"}).status_code == 400
    ok = strict_client.post("/v1/classes", json={"name": "Physics 100L", "createdByDisplayName": "Ada"})
    assert ok.status_code == 201 and ok.json()["class"]["level"] is None


def test_a_class_can_be_made_with_its_courses_and_weekly_times(strict_client):
    other = {"code": "GET 301", "title": "Fluid Mechanics", "schedule": [{"day": "Tuesday", "start": "14:00", "end": "16:00"}]}
    made = new_class(strict_client, courses=[STATS, other])
    courses = made["courses"]
    assert [c["code"] for c in courses] == ["GET 305", "GET 301"]
    stats = courses[0]
    assert (stats["units"], stats["lecturer"]) == (3, "Dr. Okafor")
    # Week order, not the order they were typed in.
    assert [(s["day"], s["start"], s["end"], s["venue"]) for s in stats["schedule"]] == [
        ("mon", "08:00", "09:00", "Room 4"), ("wed", "10:00", "12:00", "Lecture Theatre 2")]
    assert courses[1]["units"] is None and courses[1]["schedule"][0]["day"] == "tue"
    headers = member_headers(made["member"]["memberToken"])
    seen = strict_client.get(f"/v1/classes/{made['class']['id']}", headers=headers).json()
    assert seen["courses"] == seen["subjects"] and len(seen["courses"]) == 2
    listed = strict_client.get(f"/v1/classes/{made['class']['id']}/courses", headers=headers).json()["courses"]
    assert [c["id"] for c in listed] == [c["id"] for c in courses]


@pytest.mark.parametrize("bad", [
    {"day": "someday", "start": "08:00", "end": "09:00"},
    {"day": "mon", "start": "8am", "end": "09:00"},
    {"day": "mon", "start": "09:00", "end": "09:00"},
    {"day": "mon", "start": "10:00", "end": "09:00"},
    {"day": "mon", "start": "24:00", "end": "25:00"},
    {"start": "08:00", "end": "09:00"},
])
def test_bad_weekly_times_are_refused(strict_client, bad):
    made = new_class(strict_client)
    headers = member_headers(made["member"]["memberToken"])
    reply = strict_client.post(f"/v1/classes/{made['class']['id']}/courses", headers=headers,
                               json={"code": "GET 1", "title": "T", "schedule": [bad]})
    assert reply.status_code == 400, reply.text


def test_course_details_are_validated(strict_client):
    made = new_class(strict_client)
    url = f"/v1/classes/{made['class']['id']}/courses"
    headers = member_headers(made["member"]["memberToken"])
    for body in ({"title": "T"}, {"code": "X"}, {"code": "X", "title": "T", "units": -1},
                 {"code": "X", "title": "T", "units": 2.5}, {"code": "X", "title": "T", "units": "3"},
                 {"code": "X" * 41, "title": "T"}, {"code": "X", "title": "T", "schedule": "mon"},
                 {"code": "X", "title": "T", "schedule": [{"day": "mon", "start": "08:00", "end": "09:00"}] * 2}):
        assert strict_client.post(url, headers=headers, json=body).status_code == 400, body
    assert strict_client.post(url, headers=headers, json={"code": "X", "title": "T", "units": 0}).status_code == 201


def test_only_editors_add_change_and_remove_courses(strict_client):
    client, t = strict_client, team(strict_client)
    url = f"/v1/classes/{t['class']['id']}/courses"
    assert client.post(url, headers=t["member"], json=STATS).status_code == 403
    made = client.post(url, headers=t["editor"], json=STATS)
    assert made.status_code == 201, made.text
    course = made.json()["course"]
    assert client.patch(f"/v1/courses/{course['id']}", headers=t["member"], json={"units": 4}).status_code == 403
    assert client.delete(f"/v1/courses/{course['id']}", headers=t["member"]).status_code == 403
    assert client.put(f"/v1/courses/{course['id']}/schedule", headers=t["member"], json={"schedule": []}).status_code == 403
    assert client.post(url, headers=t["editor"], json={"code": "get 305", "title": "Again"}).status_code == 409


def test_the_lowest_role_for_courses_can_be_changed(tmp_settings, provider):
    settings = dataclasses.replace(tmp_settings, legacy_invite_role="member", course_role="member")
    with TestClient(create_app(settings=settings, provider=provider, worker_mode="sync")) as client:
        t = team(client)
        reply = client.post(f"/v1/classes/{t['class']['id']}/courses", headers=t["member"], json=STATS)
        assert reply.status_code == 201, reply.text


def test_changing_a_course_and_its_weekly_times(strict_client):
    client, t = strict_client, team(strict_client)
    course = client.post(f"/v1/classes/{t['class']['id']}/courses", headers=t["editor"], json=STATS).json()["course"]
    url = f"/v1/courses/{course['id']}"
    changed = client.patch(url, headers=t["editor"], json={"units": 4, "lecturer": None, "title": "Statistics"}).json()["course"]
    assert (changed["units"], changed["lecturer"], changed["title"], changed["code"]) == (4, None, "Statistics", "GET 305")
    assert len(changed["schedule"]) == 2, "times are untouched when schedule is not sent"
    replaced = client.put(f"{url}/schedule", headers=t["editor"],
                          json={"schedule": [{"day": "fri", "start": "13:00", "end": "15:00", "venue": "Lab"}]}).json()["course"]
    assert [(s["day"], s["venue"]) for s in replaced["schedule"]] == [("fri", "Lab")]
    cleared = client.patch(url, headers=t["editor"], json={"schedule": []}).json()["course"]
    assert cleared["schedule"] == []
    assert client.patch(url, headers=t["editor"], json={}).status_code == 400
    second = client.post(f"/v1/classes/{t['class']['id']}/courses", headers=t["editor"], json={"code": "GET 301", "title": "Fluids"}).json()["course"]
    assert client.patch(f"/v1/courses/{second['id']}", headers=t["editor"], json={"code": "GET 305"}).status_code == 409
    assert client.patch(f"/v1/courses/{second['id']}", headers=t["editor"], json={"code": "GET 301"}).status_code == 200


def test_lessons_belong_to_a_course(strict_client):
    client, t = strict_client, team(strict_client)
    class_id = t["class"]["id"]
    lessons = f"/v1/classes/{class_id}/lectures"
    body = {"title": "Week 1", "lectureDate": "2026-11-09"}
    empty = client.post(lessons, headers=t["member"], json=body)
    assert empty.status_code == 400 and empty.json()["error"]["code"] == "course_required"
    stats = client.post(f"/v1/classes/{class_id}/courses", headers=t["editor"], json=STATS).json()["course"]
    fluids = client.post(f"/v1/classes/{class_id}/courses", headers=t["editor"], json={"code": "GET 301", "title": "Fluids"}).json()["course"]
    made = client.post(lessons, headers=t["member"], json={**body, "courseId": fluids["id"]})
    assert made.status_code == 201, made.text
    lecture = made.json()["lecture"]
    assert (lecture["courseId"], lecture["courseCode"], lecture["courseTitle"]) == (fluids["id"], "GET 301", "Fluids")
    assert lecture["subjectId"] == fluids["id"], "the older names still work"
    legacy = client.post(lessons, headers=t["member"], json={**body, "subjectId": stats["id"]}).json()["lecture"]
    assert legacy["courseId"] == stats["id"]
    assert client.post(lessons, headers=t["member"], json={**body, "courseId": "sub_nope"}).status_code == 404
    other = new_class(client)
    foreign = client.post(f"/v1/classes/{other['class']['id']}/courses", headers=member_headers(other["member"]["memberToken"]), json=STATS).json()["course"]
    assert client.post(lessons, headers=t["member"], json={**body, "courseId": foreign["id"]}).status_code == 404
    seen = client.get(f"/v1/classes/{class_id}", headers=t["member"]).json()
    counts = {c["code"]: c["lessonCount"] for c in seen["courses"]}
    assert counts == {"GET 305": 1, "GET 301": 1}
    assert {row["courseId"] for row in seen["lectures"]} == {stats["id"], fluids["id"]}


def test_a_course_with_lessons_cannot_be_removed(strict_client):
    client, t = strict_client, team(strict_client)
    class_id = t["class"]["id"]
    course = client.post(f"/v1/classes/{class_id}/courses", headers=t["editor"], json=STATS).json()["course"]
    lesson = client.post(f"/v1/classes/{class_id}/lectures", headers=t["member"],
                         json={"title": "W1", "lectureDate": "2026-11-09", "courseId": course["id"]}).json()["lecture"]
    blocked = client.delete(f"/v1/courses/{course['id']}", headers=t["editor"])
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "course_has_lessons"
    assert client.delete(f"/v1/lectures/{lesson['id']}", headers=t["editor"]).status_code == 204
    assert client.delete(f"/v1/courses/{course['id']}", headers=t["editor"]).status_code == 204
    assert client.get(f"/v1/classes/{class_id}/courses", headers=t["member"]).json()["courses"] == []
    assert client.delete(f"/v1/courses/{course['id']}", headers=t["editor"]).status_code == 404


def test_class_details_can_be_changed_by_editors(strict_client):
    client, t = strict_client, team(strict_client)
    url = f"/v1/classes/{t['class']['id']}"
    assert client.patch(url, headers=t["member"], json={"name": "Hijacked"}).status_code == 403
    done = client.patch(url, headers=t["editor"], json={"name": "400L Systems Engineering", "level": "400L", "session": None})
    assert done.status_code == 200, done.text
    assert (done.json()["class"]["name"], done.json()["class"]["level"]) == ("400L Systems Engineering", "400L")
    assert client.patch(url, headers=t["editor"], json={"name": ""}).status_code == 400
    assert client.patch(url, headers=t["editor"], json={}).status_code == 400
    seen = client.get(url, headers=t["member"]).json()["class"]
    assert seen["name"] == seen["title"] == "400L Systems Engineering"


def test_an_older_client_that_sends_a_course_code_still_works(strict_client):
    reply = strict_client.post("/v1/classes", json={"courseCode": "MEE 301", "title": "Fluid Mechanics", "createdByDisplayName": "Ada"})
    assert reply.status_code == 201, reply.text
    made = reply.json()
    assert made["class"]["name"] == "Fluid Mechanics" and made["class"]["courseCode"] == "MEE 301"
    assert [c["code"] for c in made["courses"]] == ["MEE 301"] and made["subject"]["code"] == "MEE 301"
    joined = join(strict_client, made["class"]["inviteToken"], "Bola").json()
    assert joined["class"]["name"] == "Fluid Mechanics" and joined["class"]["courseCode"] == "MEE 301"


def test_deleting_the_class_removes_its_weekly_times(strict_client, app):
    client, t = strict_client, team(strict_client)
    client.post(f"/v1/classes/{t['class']['id']}/courses", headers=t["editor"], json=STATS)
    assert client.delete(f"/v1/classes/{t['class']['id']}", headers=t["owner"]).status_code == 204
    db = client.app.state.db
    assert db.execute("SELECT COUNT(*) AS n FROM course_slots").fetchone()["n"] == 0
    assert db.execute("SELECT COUNT(*) AS n FROM subjects").fetchone()["n"] == 0


# ---- Migration to schema 8 (both engines)

@pytest.fixture(params=["sqlite", "postgres"])
def open_engine(request, tmp_path, pg_url):
    if request.param == "postgres":
        if not pg_url:
            pytest.skip("run with LECTIO_TEST_BACKEND=postgres")
        return lambda: PostgresDatabase(pg_url)
    if pg_url:
        pytest.skip("SQLite run only")
    return lambda: Database(tmp_path / "v8.sqlite3")


def test_the_course_migration_gives_every_class_a_first_course(open_engine):
    db = open_engine()
    db.execute("INSERT INTO classes(id, course_code, title, invite_token, created_at) VALUES ('c1','MEE 301','Fluid Mechanics','tok_1','2026-11-01T00:00:00Z')")
    db.execute("INSERT INTO classes(id, course_code, title, invite_token, created_at) VALUES ('c2','PHY 101','Physics','tok_2','2026-11-01T00:00:00Z')")
    db.execute("INSERT INTO subjects(id, class_id, code, title, created_by, created_at) VALUES ('sub_keep','c2','PHY 101','Physics','Ada','2026-11-01T00:00:00Z')")
    for lecture_id, class_id, subject in (("l1", "c1", None), ("l2", "c2", "sub_keep")):
        db.execute(
            "INSERT INTO lectures(id, class_id, title, lecture_date, status, revision, created_at, updated_at, subject_id) "
            "VALUES (?,?,?,?,?,?,?,?,?)", (lecture_id, class_id, "t", "2026-11-03", "draft", 0, "2026-11-03T00:00:00Z", "2026-11-03T00:00:00Z", subject))
    db.execute("DELETE FROM schema_migrations WHERE version = ?", (SCHEMA_VERSION,))
    db.close()
    again = open_engine()
    try:
        first = again.execute("SELECT * FROM subjects WHERE class_id = 'c1'").fetchall()
        assert [(r["code"], r["title"]) for r in first] == [("MEE 301", "Fluid Mechanics")]
        assert first[0]["units"] is None and first[0]["lecturer"] is None
        lecture = again.execute("SELECT subject_id FROM lectures WHERE id = 'l1'").fetchone()
        assert lecture["subject_id"] == first[0]["id"]
        assert [r["id"] for r in again.execute("SELECT id FROM subjects WHERE class_id = 'c2'").fetchall()] == ["sub_keep"]
        assert again.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()["v"] == SCHEMA_VERSION
        cls = again.execute("SELECT level, department, session FROM classes WHERE id = 'c1'").fetchone()
        assert (cls["level"], cls["department"], cls["session"]) == (None, None, None)
    finally:
        again.close()
