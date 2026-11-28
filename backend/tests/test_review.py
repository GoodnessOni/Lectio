"""Editor review before publish, unclear-audio markers, and the last good pack."""

import pytest

from app.provider import ProviderError, normalize_transcript
from tests.conftest import auth_headers
from tests.test_roles import _lesson, _setup


def transcript_with_doubt():
    return {
        "language": "en",
        "segments": [
            {"id": "seg_001", "startSec": 0.0, "endSec": 2.0, "text": "Today we study Bernoulli.", "confidence": 0.93},
            {"id": "seg_002", "startSec": 2.0, "endSec": 4.0, "text": "The value is, um, something.", "confidence": 0.31},
            {"id": "seg_003", "startSec": 4.0, "endSec": 6.0, "text": "Thank you.", "confidence": 0.9, "noSpeechProb": 0.9},
            {"id": "seg_004", "startSec": 6.0, "endSec": 8.0, "text": "No confidence data here."},
        ],
    }


def clean_transcript(label="B"):
    return {
        "language": "en",
        "segments": [
            {"id": "seg_001", "startSec": 0.0, "endSec": 2.0, "text": f"Bernoulli take {label}.", "confidence": 0.95},
            {"id": "seg_002", "startSec": 2.0, "endSec": 4.0, "text": "Pressure plus kinetic plus height.", "confidence": 0.9},
        ],
    }


def add_recording(client, headers, lecture_id, audio_dir, who="David"):
    with audio_dir["clean"].open("rb") as handle:
        response = client.post(
            f"/v1/lectures/{lecture_id}/recordings",
            headers=headers,
            files={"file": ("clean.wav", handle, "application/octet-stream")},
            data={"uploadedBy": who},
        )
    assert response.status_code == 201, response.text
    return response.json()["recording"]


@pytest.fixture
def lesson_with_recording(strict_client, audio_dir):
    team = _setup(strict_client)
    lesson = _lesson(strict_client, team["member"], team["class"]["id"]).json()["lecture"]
    add_recording(strict_client, team["member"], lesson["id"], audio_dir)
    return strict_client, team, lesson


def run(client, headers, lecture_id, *, review=True, reprocess=False):
    path = "reprocess" if reprocess else "process"
    response = client.post(f"/v1/lectures/{lecture_id}/{path}", headers=headers, json={"review": review})
    assert response.status_code == 202, response.text
    return response.json()["job"]


def get(client, headers, lecture_id):
    return client.get(f"/v1/lectures/{lecture_id}", headers=headers).json()["lecture"]


def test_review_holds_the_result_and_publishes_nothing(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(transcript_with_doubt())
    job = run(client, team["editor"], lesson["id"])
    assert job["review"] is True
    seen = get(client, team["editor"], lesson["id"])
    assert seen["status"] == "draft"
    assert seen["revision"] == 0
    assert seen["notes"] is None and seen["transcript"] is None and seen["questions"] == []
    assert seen["markers"] == []
    assert seen["review"]["available"] is True
    assert seen["review"]["markerCount"] == 2
    assert seen["job"]["status"] == "succeeded" and seen["job"]["stage"] == "review"
    assert seen["export"]["available"] is False
    # Members do not see the draft, and cannot open it.
    member_view = get(client, team["member"], lesson["id"])
    assert member_view["review"] is None and member_view["notes"] is None
    assert member_view["reviewPending"] is True and seen["reviewPending"] is True
    assert client.get(f"/v1/lectures/{lesson['id']}/review", headers=team["member"]).status_code == 403


def test_markers_come_from_low_confidence_and_probable_silence(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(transcript_with_doubt())
    run(client, team["editor"], lesson["id"])
    review = client.get(f"/v1/lectures/{lesson['id']}/review", headers=team["editor"]).json()["review"]
    markers = review["markers"]
    assert [(m["segmentId"], m["reason"], m["source"]) for m in markers] == [
        ("seg_002", "low_confidence", "auto"),
        ("seg_003", "no_speech", "auto"),
    ]
    assert markers[0]["startSec"] == 2.0 and markers[0]["id"] == "mk_001"
    assert review["transcript"]["segments"][0]["confidence"] == 0.93
    assert "reasons" in review and review["publishedRevision"] == 0


def test_publish_needs_a_decision_when_markers_remain(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(transcript_with_doubt())
    run(client, team["editor"], lesson["id"])
    url = f"/v1/lectures/{lesson['id']}/review/publish"
    refused = client.post(url, headers=team["editor"], json={})
    assert refused.status_code == 409
    error = refused.json()["error"]
    assert error["code"] == "unclear_audio_markers"
    assert error["details"] == {"markerCount": 2}
    assert get(client, team["member"], lesson["id"])["revision"] == 0
    assert client.post(url, headers=team["editor"], json={"anyway": "yes"}).status_code == 400
    done = client.post(url, headers=team["editor"], json={"anyway": True})
    assert done.status_code == 200, done.text
    published = done.json()["lecture"]
    assert published["revision"] == 1 and published["status"] == "ready"
    assert published["publishedBy"] == "Editor"
    assert [m["segmentId"] for m in published["markers"]] == ["seg_002", "seg_003"]
    member_view = get(client, team["member"], lesson["id"])
    assert member_view["revision"] == 1 and len(member_view["markers"]) == 2
    assert member_view["review"] is None and member_view["reviewPending"] is False
    assert client.get(f"/v1/lectures/{lesson['id']}/review", headers=team["editor"]).status_code == 404


def test_editor_clears_markers_then_publishes_without_anyway(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(transcript_with_doubt())
    run(client, team["editor"], lesson["id"])
    cleared = client.put(
        f"/v1/lectures/{lesson['id']}/review/markers", headers=team["editor"], json={"markers": []}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["review"]["markers"] == []
    done = client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["owner"], json={})
    assert done.status_code == 200, done.text
    assert done.json()["lecture"]["markers"] == []
    assert done.json()["lecture"]["publishedBy"] == "Owner"


def test_editor_edits_adds_and_removes_markers(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(transcript_with_doubt())
    run(client, team["editor"], lesson["id"])
    url = f"/v1/lectures/{lesson['id']}/review/markers"
    edited = client.put(
        url,
        headers=team["editor"],
        json={
            "markers": [
                {"id": "mk_001", "segmentId": "seg_002", "note": "Check the board photo for the value."},
                {"segmentId": "seg_001", "note": "Lecturer coughed."},
            ]
        },
    )
    assert edited.status_code == 200, edited.text
    markers = edited.json()["review"]["markers"]
    assert [(m["segmentId"], m["source"], m["reason"]) for m in markers] == [
        ("seg_001", "editor", "manual"),
        ("seg_002", "auto", "low_confidence"),
    ]
    assert markers[1]["note"] == "Check the board photo for the value."
    assert [m["id"] for m in markers] == ["mk_001", "mk_002"]
    unknown = client.put(url, headers=team["editor"], json={"markers": [{"segmentId": "seg_999"}]})
    assert unknown.status_code == 400
    twice = client.put(url, headers=team["editor"], json={"markers": [{"segmentId": "seg_001"}, {"segmentId": "seg_001"}]})
    assert twice.status_code == 400
    not_list = client.put(url, headers=team["editor"], json={"markers": "seg_001"})
    assert not_list.status_code == 400
    # A rejected edit leaves the list as it was.
    again = client.get(f"/v1/lectures/{lesson['id']}/review", headers=team["editor"]).json()["review"]
    assert [m["segmentId"] for m in again["markers"]] == ["seg_001", "seg_002"]
    assert client.put(url, headers=team["member"], json={"markers": []}).status_code == 403
    assert len(client.put(url, headers=team["editor"], json={"markers": [{"segmentId": "seg_001", "note": "x" * 900}]}).json()["review"]["markers"][0]["note"]) == 280


def test_a_failed_review_never_wipes_the_last_good_pack(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(clean_transcript("first"))
    run(client, team["editor"], lesson["id"])
    assert client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={}).status_code == 200
    good = get(client, team["member"], lesson["id"])
    assert good["revision"] == 1 and good["notes"]["sections"]

    provider.transcribe_plan.append(ProviderError("The service is busy.", retryable=True))
    job = run(client, team["editor"], lesson["id"], reprocess=True)
    after = get(client, team["member"], lesson["id"])
    assert after["job"]["status"] == "failed"
    assert after["revision"] == 1 and after["status"] == "ready"
    assert after["notes"] == good["notes"] and after["transcript"] == good["transcript"]
    assert after["questions"] == good["questions"]
    assert get(client, team["editor"], lesson["id"])["review"] is None
    assert job["review"] is True


def test_a_failed_review_keeps_an_earlier_draft_too(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(clean_transcript("draft one"))
    run(client, team["editor"], lesson["id"])
    provider.transcribe_plan.append(ProviderError("The service is busy.", retryable=True))
    run(client, team["editor"], lesson["id"], reprocess=True)
    editor_view = get(client, team["editor"], lesson["id"])
    assert editor_view["job"]["status"] == "failed"
    assert editor_view["review"]["available"] is True
    detail = client.get(f"/v1/lectures/{lesson['id']}/review", headers=team["editor"]).json()["review"]
    assert "draft one" in detail["transcript"]["segments"][0]["text"]


def test_a_refused_publish_changes_nothing(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(clean_transcript("first"))
    run(client, team["editor"], lesson["id"])
    client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={})
    good = get(client, team["member"], lesson["id"])
    provider.transcribe_plan.append(transcript_with_doubt())
    run(client, team["editor"], lesson["id"], reprocess=True)
    refused = client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={})
    assert refused.status_code == 409
    after = get(client, team["member"], lesson["id"])
    assert after["revision"] == 1 and after["notes"] == good["notes"] and after["markers"] == good["markers"]
    assert get(client, team["editor"], lesson["id"])["review"]["markerCount"] == 2
    # Publishing anyway moves to revision 2 and replaces everything together.
    done = client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={"anyway": True})
    assert done.json()["lecture"]["revision"] == 2
    assert done.json()["lecture"]["transcript"]["segments"][1]["id"] == "seg_002"


def test_discard_removes_only_the_draft(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(clean_transcript("first"))
    run(client, team["editor"], lesson["id"])
    client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={})
    provider.transcribe_plan.append(transcript_with_doubt())
    run(client, team["editor"], lesson["id"], reprocess=True)
    assert client.delete(f"/v1/lectures/{lesson['id']}/review", headers=team["member"]).status_code == 403
    assert client.delete(f"/v1/lectures/{lesson['id']}/review", headers=team["editor"]).status_code == 204
    seen = get(client, team["editor"], lesson["id"])
    assert seen["review"] is None and seen["revision"] == 1 and seen["status"] == "ready"
    assert seen["selection"]["pendingRecordingId"] is None
    assert client.get(f"/v1/lectures/{lesson['id']}/review", headers=team["editor"]).status_code == 404


def test_a_draft_that_is_out_of_date_cannot_be_published(lesson_with_recording, provider, app):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(clean_transcript("first"))
    run(client, team["editor"], lesson["id"])
    with client.app.state.db.immediate() as db:
        db.execute("UPDATE lectures SET revision = 5 WHERE id = ?", (lesson["id"],))
    stale = client.post(f"/v1/lectures/{lesson['id']}/review/publish", headers=team["editor"], json={})
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "stale_review"


def test_review_flag_must_be_a_boolean_and_members_cannot_use_it(lesson_with_recording):
    client, team, lesson = lesson_with_recording
    bad = client.post(f"/v1/lectures/{lesson['id']}/process", headers=team["editor"], json={"review": "yes"})
    assert bad.status_code == 400
    denied = client.post(f"/v1/lectures/{lesson['id']}/process", headers=team["member"], json={"review": True})
    assert denied.status_code == 403


def test_without_review_the_old_flow_still_publishes_at_once(lesson_with_recording, provider):
    client, team, lesson = lesson_with_recording
    provider.transcribe_plan.append(transcript_with_doubt())
    run(client, team["editor"], lesson["id"], review=False)
    seen = get(client, team["member"], lesson["id"])
    assert seen["revision"] == 1 and seen["status"] == "ready"
    assert [m["segmentId"] for m in seen["markers"]] == ["seg_002", "seg_003"]


def test_transcription_confidence_is_kept_from_the_service_fields():
    transcript = normalize_transcript(
        [
            {"start": 0, "end": 1, "text": "sure", "avg_logprob": -0.1, "no_speech_prob": 0.01},
            {"start": 1, "end": 2, "text": "unsure", "avg_logprob": -2.0, "no_speech_prob": 0.8},
            {"start": 2, "end": 3, "text": "no data"},
            {"start": 3, "end": 4, "text": "bad data", "avg_logprob": "oops"},
        ]
    )
    segments = transcript["segments"]
    assert segments[0]["confidence"] == 0.9 and segments[0]["noSpeechProb"] == 0.01
    assert segments[1]["confidence"] == 0.14 and segments[1]["noSpeechProb"] == 0.8
    assert "confidence" not in segments[2] and "noSpeechProb" not in segments[2]
    assert "confidence" not in segments[3]


def test_a_version_2_database_gains_the_review_columns(tmp_path):
    import sqlite3

    from app.db import SCHEMA, Database, _migrate_v2

    path = tmp_path / "v2.sqlite3"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO schema_migrations VALUES (1, 'x')")
    conn.execute("INSERT INTO classes VALUES ('c','MEE 1','T','tok_1','2026-11-01T00:00:00Z')")
    conn.execute("INSERT INTO members(class_id, display_name, created_at) VALUES ('c','A','2026-11-01T00:00:00Z')")
    conn.execute(
        "INSERT INTO lectures(id, class_id, title, lecture_date, status, revision, created_at, updated_at) "
        "VALUES ('l','c','t','2026-11-01','ready',2,'2026-11-01T00:00:00Z','2026-11-02T00:00:00Z')"
    )
    conn.execute("BEGIN")
    _migrate_v2(conn)
    conn.execute("INSERT INTO schema_migrations VALUES (2, 'x')")
    conn.execute("COMMIT")
    conn.close()
    db = Database(path)
    row = db.execute("SELECT revision, published_at, draft_json, markers_json FROM lectures").fetchone()
    assert row["revision"] == 2 and row["published_at"] == "2026-11-02T00:00:00Z"
    assert row["draft_json"] is None and row["markers_json"] is None
    assert "review" in {r["name"] for r in db.execute("PRAGMA table_info(jobs)").fetchall()}
    from app.db import SCHEMA_VERSION

    assert db.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()["v"] == SCHEMA_VERSION
    db.close()
