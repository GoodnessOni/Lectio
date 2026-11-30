"""GraphSense in the lecture: adding, changing, removing, placement, and the offline pack."""

import json
import zipfile
from io import BytesIO

import pytest

from tests.conftest import join, member_headers
from tests.test_export import install_reader
from tests.test_photos import add_timed_recording, post_photo
from tests.test_review import clean_transcript, get, run
from tests.test_roles import _lesson, _setup

POINTS = [{"x": 0, "y": -2}, {"x": 1, "y": -1}, {"x": 2, "y": 1}, {"x": 3, "y": 2}]


@pytest.fixture
def lesson(strict_client, audio_dir):
    client = strict_client
    team = _setup(client)
    lec = _lesson(client, team["member"], team["class"]["id"]).json()["lecture"]
    return client, team, lec, audio_dir


def add_graph(client, headers, lecture_id, **extra):
    body = {"title": "Position over time", "xLabel": "time (s)", "yLabel": "position (m)", "points": POINTS, **extra}
    return client.post(f"/v1/lectures/{lecture_id}/graphs", headers=headers, json=body)


def test_a_member_adds_a_graph_with_a_sound_and_a_description(lesson):
    client, team, lec, _ = lesson
    made = add_graph(client, team["member"], lec["id"], note="From the board", timestampSec=2)
    assert made.status_code == 201, made.text
    graph = made.json()["graph"]
    assert graph["title"] == "Position over time" and graph["note"] == "From the board"
    assert graph["points"] == POINTS and graph["createdBy"] == "Member"
    assert graph["summary"].startswith("Line graph: Position over time.") and "crosses zero" in graph["summary"]
    assert graph["placement"] == "manual" and graph["timestampSec"] == 2.0
    assert 8 < graph["soundDurationSec"] < 10
    sound = client.get(graph["soundUrl"], headers=team["member"])
    assert sound.status_code == 200 and sound.headers["content-type"].startswith("audio/wav")
    assert sound.content[:4] == b"RIFF" and sound.content[8:12] == b"WAVE"
    assert get(client, team["member"], lec["id"])["graphs"][0]["id"] == graph["id"]


def test_bad_graphs_are_refused_with_a_reason(lesson):
    client, team, lec, _ = lesson
    for body in (
        {"points": POINTS},
        {"title": "x" * 121, "points": POINTS},
        {"title": "T"},
        {"title": "T", "points": [{"x": 1, "y": 1}]},
        {"title": "T", "points": [{"x": 1, "y": 1}, {"x": 1, "y": 2}]},
        {"title": "T", "points": POINTS, "timestampSec": -1},
        {"title": "T", "points": POINTS, "timestampSec": "soon"},
        {"title": "T", "points": POINTS, "photoId": "pho_nope"},
    ):
        response = client.post(f"/v1/lectures/{lec['id']}/graphs", headers=team["member"], json=body)
        assert response.status_code == 400, (body, response.text)
    bad = client.post(f"/v1/lectures/{lec['id']}/graphs", headers=team["member"], json={"title": "T", "points": [{"x": 1, "y": 1}, {"x": 1, "y": 2}]})
    assert bad.json()["error"]["code"] == "invalid_graph"
    assert get(client, team["member"], lec["id"])["graphs"] == []


def test_a_lecture_holds_a_limited_number_of_graphs(lesson):
    client, team, lec, _ = lesson
    for _ in range(30):
        assert add_graph(client, team["member"], lec["id"]).status_code == 201
    over = add_graph(client, team["member"], lec["id"])
    assert over.status_code == 400 and over.json()["error"]["code"] == "graph_limit"


def test_graphs_may_be_added_while_notes_are_being_made(lesson, audio_dir, provider):
    client, team, lec, _ = lesson
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    provider.transcribe_plan.append(clean_transcript("one"))
    run(client, team["editor"], lec["id"], review=False)
    assert add_graph(client, team["member"], lec["id"], timestampSec=3).status_code == 201


def test_a_graph_follows_its_photo_until_it_is_given_its_own_moment(lesson, tmp_path, audio_dir, provider):
    client, team, lec, _ = lesson
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    provider.transcribe_plan.append(clean_transcript("one"))
    run(client, team["editor"], lec["id"], review=False)
    photo = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T09:00:03Z"}).json()["photo"]
    graph = add_graph(client, team["member"], lec["id"], photoId=photo["id"]).json()["graph"]
    assert graph["placement"] == "photo" and graph["timestampSec"] == photo["timestampSec"] == 2.4
    assert graph["matchedSegmentId"] == "seg_002" and graph["relatedNoteHeading"]
    # Moving the photo moves the graph with it.
    client.patch(f"/v1/photos/{photo['id']}", headers=team["member"], json={"timestampSec": 0.5})
    moved = get(client, team["member"], lec["id"])["graphs"][0]
    assert moved["timestampSec"] == 0.5 and moved["matchedSegmentId"] == "seg_001"
    # A typed moment wins over the photo.
    typed = client.patch(f"/v1/graphs/{graph['id']}", headers=team["member"], json={"timestampSec": 3.5}).json()["graph"]
    assert typed["placement"] == "manual" and typed["timestampSec"] == 3.5
    # Removing the photo keeps the graph, with its own moment.
    client.delete(f"/v1/photos/{photo['id']}", headers=team["member"])
    kept = get(client, team["member"], lec["id"])["graphs"][0]
    assert kept["photoId"] is None and kept["placement"] == "manual"
    # Without a moment of its own, a graph whose photo is gone is unplaced, not guessed.
    again = client.patch(f"/v1/graphs/{graph['id']}", headers=team["member"], json={"timestampSec": None}).json()["graph"]
    assert again["placement"] == "unplaced" and again["timestampSec"] is None


def test_graphs_are_listed_in_lecture_order_with_unplaced_last(lesson):
    client, team, lec, _ = lesson
    a = add_graph(client, team["member"], lec["id"], title="Late", timestampSec=30).json()["graph"]
    b = add_graph(client, team["member"], lec["id"], title="Floating").json()["graph"]
    c = add_graph(client, team["member"], lec["id"], title="Early", timestampSec=5).json()["graph"]
    assert [g["id"] for g in get(client, team["member"], lec["id"])["graphs"]] == [c["id"], a["id"], b["id"]]


def test_changing_a_graph_redraws_the_sound_and_rewrites_the_description(lesson):
    client, team, lec, _ = lesson
    graph = add_graph(client, team["member"], lec["id"]).json()["graph"]
    old_sound = client.get(graph["soundUrl"], headers=team["member"]).content
    renamed = client.patch(f"/v1/graphs/{graph['id']}", headers=team["member"], json={"title": "Renamed", "note": ""}).json()["graph"]
    assert renamed["summary"].startswith("Line graph: Renamed.") and renamed["note"] == ""
    assert renamed["soundAssetId"] == graph["soundAssetId"]
    changed = client.patch(
        f"/v1/graphs/{graph['id']}", headers=team["member"],
        json={"points": [{"x": 0, "y": 5}, {"x": 1, "y": 4}, {"x": 2, "y": 1}]},
    ).json()["graph"]
    assert changed["soundAssetId"] != graph["soundAssetId"] and changed["points"][0]["y"] == 5
    assert "falls" in changed["summary"].lower() or "decreas" in changed["summary"].lower()
    assert client.get(changed["soundUrl"], headers=team["member"]).content != old_sound
    assert client.get(graph["soundUrl"], headers=team["member"]).status_code == 404
    assert client.patch(f"/v1/graphs/{graph['id']}", headers=team["member"], json={}).status_code == 400
    assert client.patch(f"/v1/graphs/{graph['id']}", headers=team["member"], json={"points": [[1, 1]]}).status_code == 400


def test_only_the_person_who_added_a_graph_or_an_editor_may_change_or_remove_it(lesson):
    client, team, lec, _ = lesson
    graph = add_graph(client, team["member"], lec["id"]).json()["graph"]
    other = join(client, team["invite"], "Other").json()["member"]
    other_headers = member_headers(other["memberToken"])
    assert client.patch(f"/v1/graphs/{graph['id']}", headers=other_headers, json={"title": "Mine"}).status_code == 403
    assert client.delete(f"/v1/graphs/{graph['id']}", headers=other_headers).status_code == 403
    assert client.patch(f"/v1/graphs/{graph['id']}", headers=team["editor"], json={"title": "Edited"}).status_code == 200
    assert client.delete(f"/v1/graphs/{graph['id']}", headers=team["member"]).status_code == 204
    assert get(client, team["owner"], lec["id"])["graphs"] == []
    assert client.get(graph["soundUrl"], headers=team["member"]).status_code == 404
    assert client.delete(f"/v1/graphs/{graph['id']}", headers=team["owner"]).status_code == 404


def test_a_graph_from_another_class_cannot_be_reached(strict_client):
    client = strict_client
    one, two = _setup(client), _setup(client)
    lec = _lesson(client, one["member"], one["class"]["id"]).json()["lecture"]
    graph = add_graph(client, one["member"], lec["id"]).json()["graph"]
    assert add_graph(client, two["owner"], lec["id"]).status_code == 404
    assert client.patch(f"/v1/graphs/{graph['id']}", headers=two["owner"], json={"title": "x"}).status_code == 404
    assert client.delete(f"/v1/graphs/{graph['id']}", headers=two["owner"]).status_code == 404
    assert client.get(graph["soundUrl"], headers=two["owner"]).status_code == 404
    # A photo from another lecture cannot be attached.
    other = _lesson(client, one["member"], one["class"]["id"], title="Week 4").json()["lecture"]
    assert add_graph(client, one["member"], other["id"], photoId="pho_x").status_code == 400


def test_the_pack_carries_the_graph_sound_and_its_description(lesson, audio_dir, provider, tmp_settings):
    client, team, lec, _ = lesson
    install_reader(tmp_settings)
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    provider.transcribe_plan.append(clean_transcript("one"))
    graph = add_graph(client, team["member"], lec["id"], timestampSec=1).json()["graph"]
    run(client, team["editor"], lec["id"], review=False)
    pack = client.get(f"/v1/lectures/{lec['id']}/export", headers=team["member"])
    assert pack.status_code == 200, pack.text
    zf = zipfile.ZipFile(BytesIO(pack.content))
    manifest = json.loads(zf.read("manifest.json"))
    entry = manifest["graphs"][0]
    assert entry["id"] == graph["id"] and entry["soundUrl"] == f"graphs/{graph['id']}.wav"
    assert entry["summary"] == graph["summary"] and entry["points"] == POINTS
    assert zf.read(entry["soundUrl"])[:4] == b"RIFF"
    assert "/v1/media" not in json.dumps(manifest["graphs"])


def test_deleting_a_lesson_removes_its_graphs_and_sounds(lesson):
    client, team, lec, _ = lesson
    graph = add_graph(client, team["member"], lec["id"]).json()["graph"]
    assert client.delete(f"/v1/lectures/{lec['id']}", headers=team["editor"]).status_code == 204
    assert client.get(graph["soundUrl"], headers=team["member"]).status_code == 404
    assert client.delete(f"/v1/graphs/{graph['id']}", headers=team["owner"]).status_code == 404


@pytest.mark.sqlite_only
def test_schema_v7_adds_graphs_and_keeps_older_lectures_working(lesson):
    client, team, lec, _ = lesson
    db = client.app.state.db
    cols = {r["name"] for r in db.execute("PRAGMA table_info(graphs)").fetchall()}
    assert {"lecture_id", "photo_id", "points_json", "summary", "asset_id", "timestamp_sec"} <= cols
    assert get(client, team["member"], lec["id"])["graphs"] == []
