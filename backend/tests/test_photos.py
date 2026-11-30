"""Board photo matching: where each photo lands on the lecture timeline."""

import json
import struct
import zipfile
from io import BytesIO

import pytest

from app import photos as photos_mod
from tests.audio_gen import write_png
from tests.test_export import install_reader
from tests.test_review import add_recording, clean_transcript, get, run
from tests.test_roles import _lesson, _setup

START = "2026-11-29T09:00:00Z"


def jpeg_with_exif(taken="2026:11:29 10:00:01", offset="+01:00", endian="<", with_exif_ifd=True):
    """A tiny JPEG whose only real content is an EXIF block."""
    def ascii_value(text):
        return text.encode() + b"\x00"

    stamp, off = ascii_value(taken), ascii_value(offset) if offset else None
    e = endian
    # TIFF header, IFD0 with one entry (ExifIFD pointer), then the Exif IFD.
    ifd0_at = 8
    exif_ifd_at = ifd0_at + 2 + 12 + 4
    entries = [(0x9003, 2, len(stamp))]
    if off:
        entries.append((0x9011, 2, len(off)))
    data_at = exif_ifd_at + 2 + 12 * len(entries) + 4
    blob = b""
    exif = struct.pack(e + "H", len(entries))
    for tag, kind, count in entries:
        value = stamp if tag == 0x9003 else off
        exif += struct.pack(e + "HHII", tag, kind, count, data_at + len(blob))
        blob += value
    exif += struct.pack(e + "I", 0)
    ifd0 = struct.pack(e + "H", 1) + struct.pack(e + "HHII", 0x8769, 4, 1, exif_ifd_at) + struct.pack(e + "I", 0)
    tiff = (b"II" if e == "<" else b"MM") + struct.pack(e + "HI", 42, 8) + ifd0 + (exif if with_exif_ifd else b"") + blob
    body = b"Exif\x00\x00" + tiff
    app1 = b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body
    return b"\xff\xd8" + app1 + b"\xff\xdb\x00\x04\x00\x00" + b"\xff\xd9" + b"\x00" * 16


@pytest.fixture
def lesson(strict_client, audio_dir):
    client = strict_client
    team = _setup(client)
    lec = _lesson(client, team["member"], team["class"]["id"]).json()["lecture"]
    return client, team, lec, audio_dir


def add_timed_recording(client, headers, lecture_id, audio_dir, started=START):
    with audio_dir["clean"].open("rb") as handle:
        response = client.post(
            f"/v1/lectures/{lecture_id}/recordings",
            headers=headers,
            files={"file": ("clean.wav", handle, "application/octet-stream")},
            data={"uploadedBy": "David", **({"startedAt": started} if started else {})},
        )
    assert response.status_code == 201, response.text
    return response.json()["recording"]


def post_photo(client, headers, lecture_id, tmp_path, *, data=None, content=None, name="board.png"):
    path = tmp_path / name
    if content is None:
        write_png(path)
        content = path.read_bytes()
    mime = "image/jpeg" if content[:2] == b"\xff\xd8" else "image/png"
    return client.post(
        f"/v1/lectures/{lecture_id}/photos",
        headers=headers,
        files={"file": (name, BytesIO(content), mime)},
        data=data or {},
    )


def test_exif_reader_handles_both_byte_orders_and_garbage(tmp_path):
    for endian in ("<", ">"):
        path = tmp_path / f"a{endian == '<'}.jpg"
        path.write_bytes(jpeg_with_exif(endian=endian))
        naive, offset = photos_mod.read_exif_time(path)
        assert naive.isoformat() == "2026-11-29T10:00:01" and offset == 60
    no_offset = tmp_path / "b.jpg"
    no_offset.write_bytes(jpeg_with_exif(offset=None))
    assert photos_mod.read_exif_time(no_offset)[1] is None
    for junk in (b"", b"\xff\xd8", b"\xff\xd8\xff\xe1\x00\x08Exif\x00\x00II", b"not a jpeg at all", b"\xff\xd8" + b"\xff\xe1\xff\xff" + b"x" * 50):
        path = tmp_path / "junk.jpg"
        path.write_bytes(junk)
        assert photos_mod.read_exif_time(path) is None
    bad_date = tmp_path / "c.jpg"
    bad_date.write_bytes(jpeg_with_exif(taken="2026:13:99 99:99:99"))
    assert photos_mod.read_exif_time(bad_date) is None


def test_typed_time_is_still_accepted_and_always_wins(lesson, tmp_path):
    client, team, lec, audio_dir = lesson
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    made = post_photo(client, team["member"], lec["id"], tmp_path, data={"timestampSec": "1.5", "capturedAt": "2026-11-29T09:00:00Z", "caption": "Carnot"})
    assert made.status_code == 201, made.text
    photo = made.json()["photo"]
    assert photo["placement"] == "manual" and photo["timestampSec"] == 1.5 and photo["placedBy"] == "person"
    assert photo["uploadedBy"] == "Member" and photo["caption"] == "Carnot"


def test_photo_is_matched_by_capture_time(lesson, tmp_path):
    client, team, lec, audio_dir = lesson
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    made = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T09:00:01.250Z"})
    assert made.status_code == 201, made.text
    photo = made.json()["photo"]
    assert photo["placement"] == "matched" and photo["placedBy"] == "device"
    assert photo["timestampSec"] == 1.2 or photo["timestampSec"] == 1.3
    assert photo["capturedAt"] == "2026-11-29T09:00:01.250000Z"
    # A little before the start or after the end is still the same lecture, clamped to the recording.
    early = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T08:59:30Z"}).json()["photo"]
    assert early["placement"] == "matched" and early["timestampSec"] == 0.0
    late = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T09:00:50Z"}).json()["photo"]
    assert late["placement"] == "matched" and late["timestampSec"] == 2.4


def test_exif_time_beats_the_device_clock_and_uses_its_own_offset(lesson, tmp_path):
    client, team, lec, audio_dir = lesson
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    # EXIF says 10:00:01 at +01:00, which is 09:00:01 UTC, one second into the recording.
    jpg = jpeg_with_exif()
    photo = post_photo(client, team["member"], lec["id"], tmp_path, content=jpg, name="b.jpg", data={"capturedAt": "2026-11-29T15:00:00Z"}).json()["photo"]
    assert photo["placement"] == "matched" and photo["placedBy"] == "exif" and photo["timestampSec"] == 1.0
    # With no offset in the file, the browser's own offset is used (Lagos is UTC+1, sent as 60).
    naive = jpeg_with_exif(offset=None)
    again = post_photo(client, team["member"], lec["id"], tmp_path, content=naive, name="c.jpg", data={"tzOffsetMinutes": "60"}).json()["photo"]
    assert again["placedBy"] == "exif" and again["timestampSec"] == 1.0
    # With no offset anywhere, the naive time is not trusted and the device time is used instead.
    guess = post_photo(client, team["member"], lec["id"], tmp_path, content=naive, name="d.jpg", data={"capturedAt": "2026-11-29T09:00:02Z"}).json()["photo"]
    assert guess["placedBy"] == "device" and guess["timestampSec"] == 2.0


def test_photos_are_never_guessed(lesson, tmp_path):
    client, team, lec, audio_dir = lesson
    no_time = post_photo(client, team["member"], lec["id"], tmp_path).json()["photo"]
    assert no_time["placement"] == "unplaced" and no_time["timestampSec"] is None and no_time["unplacedReason"] == "no_time"
    untimed = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T09:00:01Z"}).json()["photo"]
    assert untimed["unplacedReason"] == "no_recording_start"
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    far = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-30T09:00:01Z"}).json()["photo"]
    assert far["placement"] == "unplaced" and far["unplacedReason"] == "outside_recording"
    # Earlier photos are re-evaluated once a recording with a start time exists.
    shown = {p["id"]: p for p in get(client, team["member"], lec["id"])["photos"]}
    assert shown[untimed["id"]]["placement"] == "matched"
    assert shown[no_time["id"]]["placement"] == "unplaced"
    # Placed photos come first, in time order. Unplaced photos come last.
    order = [p["placement"] for p in get(client, team["member"], lec["id"])["photos"]]
    assert order == sorted(order, key=lambda value: value == "unplaced")


def test_bad_photo_input_is_refused(lesson, tmp_path):
    client, team, lec, audio_dir = lesson
    for data in ({"timestampSec": "-3"}, {"timestampSec": "abc"}, {"capturedAt": "yesterday"}, {"tzOffsetMinutes": "9999"}):
        assert post_photo(client, team["member"], lec["id"], tmp_path, data=data).status_code == 400
    bad = add_timed_recording(client, team["member"], lec["id"], audio_dir, started=None)
    assert bad["startedAt"] is None
    with audio_dir["noisy"].open("rb") as handle:
        refused = client.post(
            f"/v1/lectures/{lec['id']}/recordings", headers=team["member"],
            files={"file": ("n.wav", handle, "application/octet-stream")}, data={"uploadedBy": "x", "startedAt": "soon"},
        )
    assert refused.status_code == 400


def test_chunked_upload_accepts_a_start_time(lesson, audio_dir):
    client, team, lec, _ = lesson
    data = audio_dir["clean"].read_bytes()
    started = client.post(
        f"/v1/lectures/{lec['id']}/uploads", headers=team["member"],
        json={"fileName": "clean.wav", "sizeBytes": len(data)},
    ).json()["upload"]
    put = client.put(f"/v1/uploads/{started['id']}?offset=0", headers=team["member"], content=data)
    assert put.status_code == 200, put.text
    done = client.post(f"/v1/uploads/{started['id']}/complete", headers=team["member"], json={"startedAt": "2026-11-29T10:00:00+01:00"})
    assert done.status_code == 201, done.text
    assert done.json()["recording"]["startedAt"] == "2026-11-29T09:00:00Z"


def test_matching_names_the_nearest_segment_and_note(lesson, tmp_path, provider):
    client, team, lec, audio_dir = lesson
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    provider.transcribe_plan.append(clean_transcript("one"))
    run(client, team["editor"], lec["id"], review=False)
    photo = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T09:00:03Z"}).json()["photo"]
    assert photo["matchedSegmentId"] == "seg_002"
    assert photo["relatedNoteId"] is not None and photo["relatedNoteHeading"]
    far = post_photo(client, team["member"], lec["id"], tmp_path, data={"timestampSec": "0"}).json()["photo"]
    assert far["matchedSegmentId"] == "seg_001"


def test_changing_and_resetting_a_photo(lesson, tmp_path):
    client, team, lec, audio_dir = lesson
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    photo = post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T09:00:01Z"}).json()["photo"]
    url = f"/v1/photos/{photo['id']}"
    moved = client.patch(url, headers=team["member"], json={"timestampSec": 2, "caption": "Entropy"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["photo"]["placement"] == "manual" and moved.json()["photo"]["timestampSec"] == 2.0
    assert moved.json()["photo"]["caption"] == "Entropy"
    back = client.patch(url, headers=team["member"], json={"timestampSec": None})
    assert back.json()["photo"]["placement"] == "matched" and back.json()["photo"]["timestampSec"] == 1.0
    assert back.json()["photo"]["caption"] == "Entropy"
    assert client.patch(url, headers=team["member"], json={}).status_code == 400
    assert client.patch(url, headers=team["member"], json={"timestampSec": -1}).status_code == 400
    assert client.patch(url, headers=team["member"], json={"timestampSec": "5"}).status_code == 400
    assert client.patch("/v1/photos/pho_nope", headers=team["member"], json={"timestampSec": 1}).status_code == 404


def test_only_the_uploader_or_an_editor_may_change_or_remove(lesson, tmp_path):
    client, team, lec, audio_dir = lesson
    photo = post_photo(client, team["member"], lec["id"], tmp_path).json()["photo"]
    other = client.post(f"/v1/classes/join", json={"inviteToken": team["class"]["inviteToken"], "displayName": "Tunde"}).json()["member"]
    other_headers = {"X-Member-Token": other["memberToken"]}
    url = f"/v1/photos/{photo['id']}"
    refused = client.patch(url, headers=other_headers, json={"timestampSec": 3})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "forbidden"
    assert client.delete(url, headers=other_headers).status_code == 403
    assert client.patch(url, headers=team["editor"], json={"timestampSec": 3}).status_code == 200
    media = client.get(photo["imageUrl"], headers=team["member"])
    assert media.status_code == 200
    assert client.delete(url, headers=team["member"]).status_code == 204
    assert client.get(photo["imageUrl"], headers=team["member"]).status_code == 404
    assert get(client, team["member"], lec["id"])["photos"] == []
    assert client.delete(url, headers=team["member"]).status_code == 404


def test_a_photo_from_another_class_cannot_be_touched(strict_client, tmp_path):
    client = strict_client
    one, two = _setup(client), _setup(client)
    lec = _lesson(client, one["member"], one["class"]["id"]).json()["lecture"]
    photo = post_photo(client, one["member"], lec["id"], tmp_path).json()["photo"]
    assert client.patch(f"/v1/photos/{photo['id']}", headers=two["owner"], json={"timestampSec": 1}).status_code == 404
    assert client.delete(f"/v1/photos/{photo['id']}", headers=two["owner"]).status_code == 404


def test_pack_carries_the_placement_and_unplaced_photos(lesson, tmp_path, provider, tmp_settings):
    client, team, lec, audio_dir = lesson
    install_reader(tmp_settings)
    add_timed_recording(client, team["member"], lec["id"], audio_dir)
    provider.transcribe_plan.append(clean_transcript("one"))
    post_photo(client, team["member"], lec["id"], tmp_path, data={"capturedAt": "2026-11-29T09:00:01Z"})
    post_photo(client, team["member"], lec["id"], tmp_path)
    run(client, team["editor"], lec["id"], review=False)
    pack = client.get(f"/v1/lectures/{lec['id']}/export", headers=team["member"])
    assert pack.status_code == 200, pack.text
    zf = zipfile.ZipFile(BytesIO(pack.content))
    manifest = json.loads(zf.read("manifest.json"))
    kinds = [p["placement"] for p in manifest["photos"]]
    assert kinds == ["matched", "unplaced"]
    assert all(p["imageUrl"].startswith("photos/") for p in manifest["photos"])


def test_deleting_a_lesson_removes_its_photos(lesson, tmp_path):
    client, team, lec, _ = lesson
    photo = post_photo(client, team["member"], lec["id"], tmp_path).json()["photo"]
    assert client.delete(f"/v1/lectures/{lec['id']}", headers=team["editor"]).status_code == 204
    assert client.get(photo["imageUrl"], headers=team["member"]).status_code == 404


@pytest.mark.sqlite_only
def test_schema_v5_keeps_existing_photos_as_typed_times(lesson):
    client, team, lec, _ = lesson
    db = client.app.state.db
    cols = {r["name"] for r in db.execute("PRAGMA table_info(photos)").fetchall()}
    assert {"uploaded_by", "captured_at", "capture_source", "placement"} <= cols
    assert "started_at" in {r["name"] for r in db.execute("PRAGMA table_info(recordings)").fetchall()}
    # A row written the old way, without the new columns, reads as a typed time.
    cls_id = team["class"]["id"]
    with db.immediate():
        db.execute(
            "INSERT INTO assets(id, class_id, lecture_id, kind, mime_type, rel_path, size_bytes) "
            "VALUES ('ast_old', ?, ?, 'photo', 'image/png', 'none.png', 1)", (cls_id, lec["id"]),
        )
        db.execute(
            "INSERT INTO photos(id, lecture_id, file_name, mime_type, timestamp_sec, caption, asset_id, created_at) "
            "VALUES ('pho_old', ?, 'old.png', 'image/png', 42, 'Old', 'ast_old', '2026-11-01T00:00:00Z')", (lec["id"],),
        )
    photo = get(client, team["member"], lec["id"])["photos"][0]
    assert photo["placement"] == "manual" and photo["timestampSec"] == 42.0 and photo["uploadedBy"] is None
    # An old photo with no recorded uploader can be changed by an editor, and by nobody else but "Class member".
    assert client.patch("/v1/photos/pho_old", headers=team["member"], json={"timestampSec": 1}).status_code == 403
    assert client.patch("/v1/photos/pho_old", headers=team["editor"], json={"timestampSec": 1}).status_code == 200


def test_browsers_may_send_patch_to_the_api(lesson):
    """A browser page on another origin sends a preflight first. Without PATCH there, editing a photo fails in the app."""
    client, _team, _lec, _ = lesson
    response = client.options(
        "/v1/photos/pho_x",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "x-member-token,content-type",
        },
    )
    assert response.status_code == 200, response.text
    assert "PATCH" in response.headers["access-control-allow-methods"]
