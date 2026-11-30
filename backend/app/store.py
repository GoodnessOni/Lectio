"""Data access helpers for classes, lectures, jobs, media, and members."""

from __future__ import annotations

from typing import Any

from . import photos as photos_mod
from .db import Database, dumps, loads
from .review import review_summary
from .ids import new_id, new_invite_token, new_member_token, utc_now


def class_by_id(db: Database, class_id: str) -> dict | None:
    row = db.execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    return dict(row) if row else None


def class_by_token(db: Database, token: str) -> dict | None:
    """The class that this invitation opens. A replaced or cancelled invitation opens nothing."""
    row = db.execute("SELECT * FROM classes WHERE invite_token = ? AND invite_active = 1", (token,)).fetchone()
    return dict(row) if row else None


def rotate_invite(db: Database, class_id: str, by: str) -> dict:
    """Replace the invitation. The old link stops working at once. Members keep their own tokens."""
    db.execute(
        "UPDATE classes SET invite_token = ?, invite_active = 1, invite_changed_at = ?, invite_changed_by = ? WHERE id = ?",
        (new_invite_token(), utc_now(), by, class_id),
    )
    return class_by_id(db, class_id)  # type: ignore[return-value]


def cancel_invite(db: Database, class_id: str, by: str) -> dict:
    """Turn invitations off. The stored token is replaced as well, so the old link can never come back."""
    db.execute(
        "UPDATE classes SET invite_token = ?, invite_active = 0, invite_changed_at = ?, invite_changed_by = ? WHERE id = ?",
        (new_invite_token(), utc_now(), by, class_id),
    )
    return class_by_id(db, class_id)  # type: ignore[return-value]


ROLES = ("member", "editor", "owner")
ROLE_RANK = {"member": 1, "editor": 2, "owner": 3}


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_SLOTS_PER_COURSE = 14
MAX_COURSES_PER_CLASS = 40


def create_class(
    db: Database,
    name: str,
    created_by: str,
    *,
    level: str | None = None,
    department: str | None = None,
    session: str | None = None,
    legacy_course_code: str | None = None,
) -> dict:
    """Create a class (a student group). The creator becomes the owner with a personal token.

    A class starts with no courses, except when an older client sends a course code: then that
    course is created too and the class takes its title as its name.
    """
    now = utc_now()
    cls = {
        "id": new_id("cls"),
        "course_code": legacy_course_code or "",
        "title": name,
        "level": level,
        "department": department,
        "session": session,
        "invite_token": new_invite_token(),
        "created_at": now,
    }
    db.execute(
        "INSERT INTO classes(id, course_code, title, level, department, session, invite_token, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (cls["id"], cls["course_code"], name, level, department, session, cls["invite_token"], now),
    )
    owner_token = new_member_token()
    db.execute(
        "INSERT INTO members(class_id, display_name, created_at, role, member_token, claimed_at) "
        "VALUES (?,?,?,?,?,?)",
        (cls["id"], created_by, now, "owner", owner_token, now),
    )
    cls["owner_token"] = owner_token
    cls["subject"] = (
        create_subject(db, cls["id"], legacy_course_code, name, created_by) if legacy_course_code else None
    )
    return cls


def update_class(db: Database, class_id: str, fields: dict) -> dict:
    """fields uses column names: title (the class name), level, department, session."""
    assert set(fields) <= {"title", "level", "department", "session"}
    if fields:
        sets = ", ".join(f"{name} = ?" for name in fields)
        db.execute(f"UPDATE classes SET {sets} WHERE id = ?", (*fields.values(), class_id))
    return class_by_id(db, class_id)  # type: ignore[return-value]


def create_subject(
    db: Database, class_id: str, code: str, title: str, created_by: str | None,
    units: int | None = None, lecturer: str | None = None,
) -> dict:
    """A course in a class. The table is still called subjects."""
    now = utc_now()
    subject_id = new_id("sub")
    db.execute(
        "INSERT INTO subjects(id, class_id, code, title, created_by, created_at, units, lecturer) VALUES (?,?,?,?,?,?,?,?)",
        (subject_id, class_id, code, title, created_by, now, units, lecturer),
    )
    return subject_by_id(db, subject_id)  # type: ignore[return-value]


def update_subject(db: Database, subject_id: str, fields: dict) -> dict:
    """fields uses column names: code, title, units, lecturer."""
    assert set(fields) <= {"code", "title", "units", "lecturer"}
    if fields:
        sets = ", ".join(f"{name} = ?" for name in fields)
        db.execute(f"UPDATE subjects SET {sets} WHERE id = ?", (*fields.values(), subject_id))
    return subject_by_id(db, subject_id)  # type: ignore[return-value]


def lesson_count_for_subject(db: Database, subject_id: str) -> int:
    return db.execute("SELECT COUNT(*) AS n FROM lectures WHERE subject_id = ?", (subject_id,)).fetchone()["n"]


def delete_subject(db: Database, subject_id: str) -> None:
    db.execute("DELETE FROM course_slots WHERE course_id = ?", (subject_id,))
    db.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))


def slots_for_class(db: Database, class_id: str) -> dict[str, list[dict]]:
    """Weekly times of every course in the class, keyed by course id, in week order."""
    rows = db.execute("SELECT * FROM course_slots WHERE class_id = ?", (class_id,)).fetchall()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["course_id"], []).append(dict(row))
    for items in grouped.values():
        items.sort(key=lambda r: (DAYS.index(r["day"]) if r["day"] in DAYS else 9, r["start_time"], r["id"]))
    return grouped


def slots_for_subject(db: Database, subject_id: str) -> list[dict]:
    rows = db.execute("SELECT * FROM course_slots WHERE course_id = ?", (subject_id,)).fetchall()
    items = [dict(r) for r in rows]
    items.sort(key=lambda r: (DAYS.index(r["day"]) if r["day"] in DAYS else 9, r["start_time"], r["id"]))
    return items


def replace_slots(db: Database, subject_id: str, class_id: str, slots: list[dict]) -> list[dict]:
    """Replace a course's whole weekly timetable. Each slot: day, start, end, venue."""
    db.execute("DELETE FROM course_slots WHERE course_id = ?", (subject_id,))
    now = utc_now()
    for slot in slots:
        db.execute(
            "INSERT INTO course_slots(id, course_id, class_id, day, start_time, end_time, venue, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (new_id("slt"), subject_id, class_id, slot["day"], slot["start"], slot["end"], slot.get("venue"), now),
        )
    return slots_for_subject(db, subject_id)


def subject_by_id(db: Database, subject_id: str) -> dict | None:
    row = db.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    return dict(row) if row else None


def subjects_for_class(db: Database, class_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM subjects WHERE class_id = ? ORDER BY created_at ASC, rowid ASC",
        (class_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def default_subject(db: Database, class_id: str) -> dict | None:
    """The first course of the class, or None when the class has none yet."""
    existing = subjects_for_class(db, class_id)
    return existing[0] if existing else None


def serialize_slot(slot: dict) -> dict:
    return {
        "id": slot["id"],
        "day": slot["day"],
        "start": slot["start_time"],
        "end": slot["end_time"],
        "venue": slot.get("venue"),
    }


def serialize_subject(subject: dict, lesson_count: int = 0, slots: list[dict] | None = None) -> dict:
    """A course. Also served under the older name `subject` by the API."""
    return {
        "id": subject["id"],
        "classId": subject["class_id"],
        "code": subject["code"],
        "title": subject["title"],
        "units": subject.get("units"),
        "lecturer": subject.get("lecturer"),
        "schedule": [serialize_slot(item) for item in (slots or [])],
        "createdBy": subject.get("created_by"),
        "createdAt": subject["created_at"],
        "lessonCount": lesson_count,
    }


def member_by_name(db: Database, class_id: str, display_name: str) -> dict | None:
    row = db.execute(
        "SELECT * FROM members WHERE class_id = ? AND display_name = ?", (class_id, display_name)
    ).fetchone()
    return dict(row) if row else None


def member_by_token(db: Database, token: str) -> dict | None:
    """The member a personal token belongs to.

    A token is either a member's own, or one issued to a device of the member's account (device_tokens).
    A member that was merged into another member of the same account answers as the one it was merged into.
    """
    row = db.execute("SELECT * FROM members WHERE member_token = ?", (token,)).fetchone()
    if row is None:
        held = db.execute(
            "SELECT t.class_id AS class_id, t.display_name AS display_name FROM device_tokens t "
            "JOIN devices d ON d.id = t.device_id WHERE t.token = ? AND d.revoked_at IS NULL",
            (token,),
        ).fetchone()
        if held is None:
            return None
        row = db.execute(
            "SELECT * FROM members WHERE class_id = ? AND display_name = ?", (held["class_id"], held["display_name"])
        ).fetchone()
    if row is None:
        return None
    member = dict(row)
    if member.get("merged_into"):
        target = member_by_name(db, member["class_id"], member["merged_into"])
        if target is not None:
            return target
    return member


def members_for_class(db: Database, class_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT class_id, display_name, role, created_at, claimed_at, account_id, signin_due_at FROM members "
        "WHERE class_id = ? AND merged_into IS NULL ORDER BY created_at ASC, rowid ASC",
        (class_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def join_member(db: Database, class_id: str, display_name: str) -> tuple[str, dict, str | None]:
    """Join or claim a name. Returns (outcome, member row, new token).

    outcome is "created" for a new member, "claimed" when a migrated member that never had a
    personal token takes it, or "taken" when that name already belongs to someone with a token.
    """
    now = utc_now()
    existing = member_by_name(db, class_id, display_name)
    if existing is None:
        token = new_member_token()
        db.execute(
            "INSERT INTO members(class_id, display_name, created_at, role, member_token, claimed_at) "
            "VALUES (?,?,?,?,?,?)",
            (class_id, display_name, now, "member", token, now),
        )
        return "created", member_by_name(db, class_id, display_name), token  # type: ignore[return-value]
    if not existing.get("member_token"):
        token = new_member_token()
        db.execute(
            "UPDATE members SET member_token = ?, claimed_at = ? WHERE class_id = ? AND display_name = ?",
            (token, now, class_id, display_name),
        )
        return "claimed", member_by_name(db, class_id, display_name), token  # type: ignore[return-value]
    return "taken", existing, None


def set_member_role(db: Database, class_id: str, display_name: str, role: str) -> None:
    db.execute(
        "UPDATE members SET role = ? WHERE class_id = ? AND display_name = ?",
        (role, class_id, display_name),
    )


def serialize_member(member: dict) -> dict:
    return {
        "displayName": member["display_name"],
        "role": member["role"],
        "joinedAt": member["created_at"],
        "claimed": bool(member.get("member_token") or member.get("claimed_at")),
        "signedIn": bool(member.get("account_id")),
    }


def lectures_for_class(db: Database, class_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT id, title, lecture_date, status, revision, updated_at, subject_id FROM lectures "
        "WHERE class_id = ? ORDER BY created_at DESC",
        (class_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def lecture_by_id(db: Database, lecture_id: str) -> dict | None:
    row = db.execute("SELECT * FROM lectures WHERE id = ?", (lecture_id,)).fetchone()
    return dict(row) if row else None


def create_lecture(
    db: Database, class_id: str, title: str, lecture_date: str, subject_id: str | None = None
) -> dict:
    now = utc_now()
    if subject_id is None:
        first = default_subject(db, class_id)
        subject_id = first["id"] if first else None
    lec = {
        "id": new_id("lec"),
        "class_id": class_id,
        "title": title,
        "lecture_date": lecture_date,
        "status": "draft",
        "revision": 0,
        "created_at": now,
        "updated_at": now,
    }
    db.execute(
        "INSERT INTO lectures(id, class_id, title, lecture_date, status, revision, created_at, updated_at, subject_id) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (lec["id"], class_id, title, lecture_date, "draft", 0, now, now, subject_id),
    )
    return lecture_by_id(db, lec["id"]) or lec


def touch_lecture(db: Database, lecture_id: str) -> None:
    db.execute("UPDATE lectures SET updated_at = ? WHERE id = ?", (utc_now(), lecture_id))


def recordings_for(db: Database, lecture_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM recordings WHERE lecture_id = ? AND discarded_at IS NULL ORDER BY sort_index ASC, created_at ASC",
        (lecture_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def retired_recordings_for(db: Database, lecture_id: str) -> list[dict]:
    """Recordings that were compared and then removed from storage. Only their record is kept."""
    rows = db.execute(
        "SELECT * FROM recordings WHERE lecture_id = ? AND discarded_at IS NOT NULL ORDER BY sort_index ASC, created_at ASC",
        (lecture_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def recording_by_id(db: Database, recording_id: str) -> dict | None:
    row = db.execute("SELECT * FROM recordings WHERE id = ?", (recording_id,)).fetchone()
    return dict(row) if row else None


def photos_for(db: Database, lecture_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM photos WHERE lecture_id = ? ORDER BY timestamp_sec ASC, created_at ASC",
        (lecture_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def asset_by_id(db: Database, asset_id: str) -> dict | None:
    row = db.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    return dict(row) if row else None


def add_asset(db: Database, asset_id: str, class_id: str, lecture_id: str, kind: str, mime: str, rel_path: str, size_bytes: int) -> dict:
    db.execute(
        "INSERT INTO assets(id, class_id, lecture_id, kind, mime_type, rel_path, size_bytes) "
        "VALUES (?,?,?,?,?,?,?)",
        (asset_id, class_id, lecture_id, kind, mime, rel_path, size_bytes),
    )
    return asset_by_id(db, asset_id)  # type: ignore[return-value]


def add_recording(
    db: Database,
    lecture_id: str,
    uploaded_by: str,
    file_name: str,
    mime_type: str,
    duration_sec: float,
    size_bytes: int,
    asset_id: str,
    started_at: str | None = None,
) -> dict:
    recs = recordings_for(db, lecture_id)
    now = utc_now()
    rec_id = new_id("rec")
    db.execute(
        "INSERT INTO recordings(id, lecture_id, uploaded_by, file_name, mime_type, duration_sec, "
        "size_bytes, quality_json, selected, selection_reason, asset_id, created_at, sort_index, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            rec_id,
            lecture_id,
            uploaded_by,
            file_name,
            mime_type,
            duration_sec,
            size_bytes,
            None,
            0,
            None,
            asset_id,
            now,
            len(recs),
            started_at,
        ),
    )
    touch_lecture(db, lecture_id)
    return recording_by_id(db, rec_id)  # type: ignore[return-value]


def add_photo(
    db: Database,
    lecture_id: str,
    file_name: str,
    mime_type: str,
    timestamp_sec: float | None,
    caption: str | None,
    asset_id: str,
    *,
    uploaded_by: str | None = None,
    captured_at: str | None = None,
    capture_source: str | None = None,
) -> dict:
    """timestamp_sec is a time a person typed. None means the photo is placed from its capture time."""
    now = utc_now()
    pho_id = new_id("pho")
    manual = timestamp_sec is not None
    db.execute(
        "INSERT INTO photos(id, lecture_id, file_name, mime_type, timestamp_sec, caption, asset_id, created_at, "
        "uploaded_by, captured_at, capture_source, placement) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            pho_id, lecture_id, file_name, mime_type, timestamp_sec if manual else 0.0, caption, asset_id, now,
            uploaded_by, captured_at, capture_source, "manual" if manual else "capture",
        ),
    )
    touch_lecture(db, lecture_id)
    return dict(db.execute("SELECT * FROM photos WHERE id = ?", (pho_id,)).fetchone())


def photo_by_id(db: Database, photo_id: str) -> dict | None:
    row = db.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
    return dict(row) if row else None


def update_photo(db: Database, photo_id: str, *, timestamp_sec: float | None, set_time: bool, caption: str | None, set_caption: bool) -> dict:
    """set_time with timestamp_sec None returns the photo to automatic placement."""
    photo = photo_by_id(db, photo_id)
    assert photo is not None
    if set_time:
        if timestamp_sec is None:
            db.execute("UPDATE photos SET placement = 'capture', timestamp_sec = 0 WHERE id = ?", (photo_id,))
        else:
            db.execute("UPDATE photos SET placement = 'manual', timestamp_sec = ? WHERE id = ?", (timestamp_sec, photo_id))
    if set_caption:
        db.execute("UPDATE photos SET caption = ? WHERE id = ?", (caption, photo_id))
    touch_lecture(db, photo["lecture_id"])
    return photo_by_id(db, photo_id)  # type: ignore[return-value]


BOARD_STATUSES = {"pending", "read", "unreadable", "failed"}


def set_board_result(db: Database, photo_id: str, status: str, text: str | None = None) -> None:
    """Record what reading a board photo gave. status is one of BOARD_STATUSES."""
    assert status in BOARD_STATUSES
    db.execute(
        "UPDATE photos SET board_status = ?, board_text = ?, board_read_at = ? WHERE id = ?",
        (status, text if status == "read" else None, utc_now() if status != "pending" else None, photo_id),
    )


def delete_photo(db: Database, media, photo_id: str) -> None:
    photo = photo_by_id(db, photo_id)
    if photo is None:
        return
    asset = asset_by_id(db, photo["asset_id"])
    db.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
    # A graph that sat next to this photo keeps its own moment if it had one, and is otherwise unplaced.
    db.execute("UPDATE graphs SET photo_id = NULL WHERE photo_id = ?", (photo_id,))
    db.execute("DELETE FROM assets WHERE id = ?", (photo["asset_id"],))
    touch_lecture(db, photo["lecture_id"])
    if asset:
        media.delete(asset["rel_path"])


MAX_GRAPHS_PER_LECTURE = 30


def graphs_for(db: Database, lecture_id: str) -> list[dict]:
    rows = db.execute("SELECT * FROM graphs WHERE lecture_id = ? ORDER BY created_at ASC, id ASC", (lecture_id,)).fetchall()
    return [dict(r) for r in rows]


def graph_by_id(db: Database, graph_id: str) -> dict | None:
    row = db.execute("SELECT * FROM graphs WHERE id = ?", (graph_id,)).fetchone()
    return dict(row) if row else None


def add_graph(
    db: Database, lecture_id: str, *, title: str, x_label: str | None, y_label: str | None, points: list[dict],
    note: str | None, timestamp_sec: float | None, photo_id: str | None, summary: str, asset_id: str,
    sound_duration_sec: float, created_by: str,
) -> dict:
    graph_id = new_id("gph")
    db.execute(
        "INSERT INTO graphs(id, lecture_id, photo_id, title, x_label, y_label, points_json, note, timestamp_sec, "
        "summary, asset_id, sound_duration_sec, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (graph_id, lecture_id, photo_id, title, x_label, y_label, dumps(points), note, timestamp_sec, summary,
         asset_id, sound_duration_sec, created_by, utc_now()),
    )
    touch_lecture(db, lecture_id)
    return graph_by_id(db, graph_id)  # type: ignore[return-value]


def update_graph(db: Database, graph_id: str, fields: dict) -> dict:
    """fields uses column names. Only the keys given are changed."""
    allowed = {"title", "x_label", "y_label", "points_json", "note", "timestamp_sec", "photo_id", "summary", "asset_id", "sound_duration_sec"}
    assert set(fields) <= allowed
    if fields:
        sets = ", ".join(f"{name} = ?" for name in fields)
        db.execute(f"UPDATE graphs SET {sets} WHERE id = ?", (*fields.values(), graph_id))
    graph = graph_by_id(db, graph_id)
    touch_lecture(db, graph["lecture_id"])  # type: ignore[index]
    return graph  # type: ignore[return-value]


def delete_graph(db: Database, media, graph_id: str) -> None:
    graph = graph_by_id(db, graph_id)
    if graph is None:
        return
    asset = asset_by_id(db, graph["asset_id"])
    db.execute("DELETE FROM graphs WHERE id = ?", (graph_id,))
    db.execute("DELETE FROM assets WHERE id = ?", (graph["asset_id"],))
    touch_lecture(db, graph["lecture_id"])
    if asset:
        media.delete(asset["rel_path"])


def serialize_graph(graph: dict, placed_photos_by_id: dict, transcript: dict | None, notes: dict | None) -> dict:
    photo = placed_photos_by_id.get(graph.get("photo_id")) if graph.get("photo_id") else None
    if graph.get("timestamp_sec") is not None:
        at, placement = float(graph["timestamp_sec"]), "manual"
    elif photo is not None and photo["timestampSec"] is not None:
        at, placement = float(photo["timestampSec"]), "photo"
    else:
        at, placement = None, "unplaced"
    near = photos_mod.place_at(at, transcript, notes)
    return {
        "id": graph["id"],
        "title": graph["title"],
        "xLabel": graph.get("x_label") or "",
        "yLabel": graph.get("y_label") or "",
        "points": loads(graph["points_json"]) or [],
        "note": graph.get("note") or "",
        "summary": graph["summary"],
        "photoId": graph.get("photo_id"),
        "photoCaption": (photo or {}).get("caption"),
        "timestampSec": at,
        "placement": placement,
        "matchedSegmentId": near["matchedSegmentId"],
        "relatedNoteId": near["relatedNoteId"],
        "relatedNoteHeading": near["relatedNoteHeading"],
        "soundAssetId": graph["asset_id"],
        "soundUrl": f"/v1/media/{graph['asset_id']}",
        "soundDurationSec": graph["sound_duration_sec"],
        "createdBy": graph["created_by"],
        "createdAt": graph["created_at"],
    }


def placed_graphs(db: Database, lecture: dict, photos_out: list[dict]) -> list[dict]:
    transcript = loads(lecture.get("transcript_json"))
    notes = loads(lecture.get("notes_json"))
    by_photo = {p["id"]: p for p in photos_out}
    out = [serialize_graph(g, by_photo, transcript, notes) for g in graphs_for(db, lecture["id"])]
    out.sort(key=lambda g: (g["timestampSec"] is None, g["timestampSec"] or 0.0))
    return out


def job_by_id(db: Database, job_id: str) -> dict | None:
    row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def latest_job(db: Database, lecture_id: str) -> dict | None:
    row = db.execute(
        "SELECT * FROM jobs WHERE lecture_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (lecture_id,),
    ).fetchone()
    return dict(row) if row else None


def job_is_active(job: dict | None) -> bool:
    return bool(job) and job["status"] in {"queued", "running"}


def create_job(
    db: Database,
    lecture_id: str,
    revision: int,
    target_recording_id: str | None = None,
    review: bool = False,
) -> dict:
    now = utc_now()
    job_id = new_id("job")
    db.execute(
        "INSERT INTO jobs(id, lecture_id, status, stage, revision, target_recording_id, error_json, "
        "created_at, updated_at, review) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (job_id, lecture_id, "queued", "queued", revision, target_recording_id, None, now, now, 1 if review else 0),
    )
    db.execute(
        "UPDATE lectures SET status = ?, current_job_id = ?, error_json = NULL, updated_at = ? WHERE id = ?",
        ("processing", job_id, now, lecture_id),
    )
    return job_by_id(db, job_id)  # type: ignore[return-value]


def update_job(db: Database, job_id: str, **fields: Any) -> dict:
    fields["updated_at"] = utc_now()
    if "error" in fields:
        fields["error_json"] = dumps(fields.pop("error"))
    assignments = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [job_id]
    db.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
    return job_by_id(db, job_id)  # type: ignore[return-value]


def set_pending(db: Database, lecture_id: str, recording_id: str | None, mode: str | None, explanation: str | None) -> None:
    db.execute(
        "UPDATE lectures SET pending_recording_id = ?, pending_mode = ?, pending_explanation = ?, updated_at = ? WHERE id = ?",
        (recording_id, mode, explanation, utc_now(), lecture_id),
    )


def set_qualities(db: Database, qualities: dict[str, dict]) -> None:
    for rec_id, quality in qualities.items():
        db.execute(
            "UPDATE recordings SET quality_json = ? WHERE id = ?",
            (dumps(quality), rec_id),
        )


def publish_success(
    db: Database,
    lecture: dict,
    job: dict,
    selection: dict,
    cleanup: dict | None,
    transcript: dict,
    notes: dict,
    questions: list,
    selected_recording_id: str,
    selection_reason: str,
    export_size_bytes: int | None,
    markers: list | None = None,
    published_by: str | None = None,
) -> None:
    now = utc_now()
    db.execute(
        "UPDATE lectures SET status = ?, revision = ?, error_json = NULL, selection_json = ?, "
        "cleanup_json = ?, transcript_json = ?, notes_json = ?, questions_json = ?, "
        "pending_recording_id = NULL, pending_mode = NULL, pending_explanation = NULL, "
        "export_size_bytes = ?, updated_at = ?, markers_json = ?, published_at = ?, published_by = ?, "
        "draft_json = NULL WHERE id = ?",
        (
            "ready",
            job["revision"],
            dumps(selection),
            dumps(cleanup),
            dumps(transcript),
            dumps(notes),
            dumps(questions),
            export_size_bytes,
            now,
            dumps(markers or []),
            now,
            published_by,
            lecture["id"],
        ),
    )
    db.execute(
        "UPDATE recordings SET selected = 0, selection_reason = NULL WHERE lecture_id = ?",
        (lecture["id"],),
    )
    db.execute(
        "UPDATE recordings SET selected = 1, selection_reason = ? WHERE id = ?",
        (selection_reason, selected_recording_id),
    )
    close_flags_for_new_version(db, lecture["id"], job["revision"], published_by)
    update_job(db, job["id"], status="succeeded", stage="done", error=None)


FLAG_REASONS = ("wrong", "unclear", "missing_source", "other")
FLAG_OUTCOMES = ("kept", "will_reprocess")
MAX_OPEN_FLAGS_PER_MEMBER = 20


def create_flag(
    db: Database, lecture: dict, note: dict, created_by: str, reason: str, comment: str
) -> dict:
    flag_id = new_id("flg")
    db.execute(
        "INSERT INTO flags(id, lecture_id, class_id, note_id, note_heading, revision, created_by, reason, "
        "comment, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (flag_id, lecture["id"], lecture["class_id"], note["id"], note.get("heading"),
         lecture["revision"], created_by, reason, comment, "open", utc_now()),
    )
    return flag_by_id(db, flag_id)  # type: ignore[return-value]


def flag_by_id(db: Database, flag_id: str) -> dict | None:
    row = db.execute("SELECT * FROM flags WHERE id = ?", (flag_id,)).fetchone()
    return dict(row) if row else None


def flags_for_lecture(
    db: Database, lecture_id: str, status: str | None = None, created_by: str | None = None
) -> list[dict]:
    sql = "SELECT * FROM flags WHERE lecture_id = ?"
    params: list = [lecture_id]
    if status in ("open", "resolved"):
        sql += " AND status = ?"
        params.append(status)
    if created_by is not None:
        sql += " AND created_by = ?"
        params.append(created_by)
    sql += " ORDER BY created_at DESC, rowid DESC"
    return [dict(r) for r in db.execute(sql, params).fetchall()]


def open_flag_exists(db: Database, lecture_id: str, note_id: str, created_by: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM flags WHERE lecture_id = ? AND note_id = ? AND created_by = ? AND status = 'open'",
        (lecture_id, note_id, created_by),
    ).fetchone()
    return row is not None


def count_open_flags_by(db: Database, lecture_id: str, created_by: str) -> int:
    row = db.execute(
        "SELECT COUNT(*) AS n FROM flags WHERE lecture_id = ? AND created_by = ? AND status = 'open'",
        (lecture_id, created_by),
    ).fetchone()
    return int(row["n"])


def resolve_flag(db: Database, flag_id: str, outcome: str, note: str, resolved_by: str | None) -> dict:
    db.execute(
        "UPDATE flags SET status = 'resolved', outcome = ?, resolution_note = ?, resolved_by = ?, resolved_at = ? "
        "WHERE id = ?",
        (outcome, note, resolved_by, utc_now(), flag_id),
    )
    return flag_by_id(db, flag_id)  # type: ignore[return-value]


def close_flags_for_new_version(db: Database, lecture_id: str, revision: int, resolved_by: str | None) -> None:
    """Notes are regenerated on every published version, so open flags on older text are closed."""
    db.execute(
        "UPDATE flags SET status = 'resolved', outcome = 'replaced', resolved_by = ?, resolved_at = ?, "
        "resolution_note = ? WHERE lecture_id = ? AND status = 'open' AND revision < ?",
        (resolved_by, utc_now(), f"Replaced by revision {revision}.", lecture_id, revision),
    )


def serialize_flag(flag: dict) -> dict:
    return {
        "id": flag["id"],
        "lectureId": flag["lecture_id"],
        "noteId": flag["note_id"],
        "noteHeading": flag.get("note_heading"),
        "revision": flag["revision"],
        "createdBy": flag["created_by"],
        "reason": flag["reason"],
        "comment": flag.get("comment") or "",
        "status": flag["status"],
        "outcome": flag.get("outcome"),
        "resolvedBy": flag.get("resolved_by"),
        "resolvedAt": flag.get("resolved_at"),
        "resolutionNote": flag.get("resolution_note") or "",
        "createdAt": flag["created_at"],
    }


def flag_summary(db: Database, lecture_id: str, *, editor: bool, member_name: str | None) -> dict:
    open_rows = flags_for_lecture(db, lecture_id, status="open")
    by_note: dict[str, int] = {}
    for row in open_rows:
        by_note[row["note_id"]] = by_note.get(row["note_id"], 0) + 1
    own_name = member_name or "Class member"
    mine = [
        {"id": r["id"], "noteId": r["note_id"], "status": r["status"], "reason": r["reason"], "outcome": r.get("outcome")}
        for r in flags_for_lecture(db, lecture_id, created_by=own_name)
    ]
    return {
        "open": len(open_rows) if editor else None,
        "byNote": by_note if editor else {},
        "mine": mine,
    }


def save_draft(db: Database, lecture: dict, job: dict, draft: dict) -> None:
    """Hold a finished job for editor review. The published pack is not touched."""
    now = utc_now()
    status = "ready" if (lecture.get("revision") or 0) >= 1 else "draft"
    db.execute(
        "UPDATE lectures SET draft_json = ?, status = ?, error_json = NULL, updated_at = ? WHERE id = ?",
        (dumps(draft), status, now, lecture["id"]),
    )
    update_job(db, job["id"], status="succeeded", stage="review", error=None)


def draft_for(lecture: dict) -> dict | None:
    return loads(lecture.get("draft_json"))


def set_draft(db: Database, lecture_id: str, draft: dict) -> None:
    db.execute(
        "UPDATE lectures SET draft_json = ?, updated_at = ? WHERE id = ?",
        (dumps(draft), utc_now(), lecture_id),
    )


def discard_draft(db: Database, lecture_id: str) -> None:
    status = db.execute("SELECT revision FROM lectures WHERE id = ?", (lecture_id,)).fetchone()
    state = "ready" if status and (status["revision"] or 0) >= 1 else "draft"
    db.execute(
        "UPDATE lectures SET draft_json = NULL, status = ?, pending_recording_id = NULL, pending_mode = NULL, "
        "pending_explanation = NULL, updated_at = ? WHERE id = ? AND status != 'processing'",
        (state, utc_now(), lecture_id),
    )


def publish_failure(db: Database, lecture: dict, job: dict, error: dict) -> None:
    now = utc_now()
    # Keep published artifacts if a successful revision already exists.
    if lecture["revision"] and lecture["revision"] >= 1:
        status = "ready"
        error_json = None
    else:
        status = "failed"
        error_json = dumps(error)
    db.execute(
        "UPDATE lectures SET status = ?, error_json = ?, pending_recording_id = NULL, "
        "pending_mode = NULL, pending_explanation = NULL, updated_at = ? WHERE id = ?",
        (status, error_json, now, lecture["id"]),
    )
    update_job(db, job["id"], status="failed", error=error)


def set_export_size(db: Database, lecture_id: str, size_bytes: int | None) -> None:
    db.execute(
        "UPDATE lectures SET export_size_bytes = ?, updated_at = ? WHERE id = ?",
        (size_bytes, utc_now(), lecture_id),
    )


def delete_lecture(db: Database, media, lecture_id: str) -> None:
    assets = db.execute("SELECT rel_path FROM assets WHERE lecture_id = ?", (lecture_id,)).fetchall()
    db.execute("DELETE FROM flags WHERE lecture_id = ?", (lecture_id,))
    db.execute("DELETE FROM assets WHERE lecture_id = ?", (lecture_id,))
    db.execute("DELETE FROM recordings WHERE lecture_id = ?", (lecture_id,))
    db.execute("DELETE FROM graphs WHERE lecture_id = ?", (lecture_id,))
    db.execute("DELETE FROM photos WHERE lecture_id = ?", (lecture_id,))
    db.execute("DELETE FROM jobs WHERE lecture_id = ?", (lecture_id,))
    db.execute("DELETE FROM lectures WHERE id = ?", (lecture_id,))
    for row in assets:
        media.delete(row["rel_path"])


def delete_class(db: Database, media, class_id: str) -> None:
    lectures = db.execute("SELECT id FROM lectures WHERE class_id = ?", (class_id,)).fetchall()
    for row in lectures:
        delete_lecture(db, media, row["id"])
    db.execute("DELETE FROM members WHERE class_id = ?", (class_id,))
    db.execute("DELETE FROM course_slots WHERE class_id = ?", (class_id,))
    db.execute("DELETE FROM subjects WHERE class_id = ?", (class_id,))
    db.execute("DELETE FROM classes WHERE id = ?", (class_id,))
    media.delete_class(class_id)


def serialize_job(job: dict | None) -> dict | None:
    if job is None:
        return None
    return {
        "id": job["id"],
        "lectureId": job["lecture_id"],
        "status": job["status"],
        "stage": job["stage"],
        "revision": job["revision"],
        "targetRecordingId": job["target_recording_id"],
        "review": bool(job.get("review")),
        "error": loads(job["error_json"]) if job.get("error_json") else None,
    }


def serialize_recording(rec: dict, published_selection: dict | None) -> dict:
    selected = bool(rec["selected"])
    reason = rec["selection_reason"]
    quality = loads(rec["quality_json"])
    return {
        "id": rec["id"],
        "uploadedBy": rec["uploaded_by"],
        "fileName": rec["file_name"],
        "mimeType": rec["mime_type"],
        "durationSec": rec["duration_sec"],
        "startedAt": rec.get("started_at"),
        "sizeBytes": rec["size_bytes"],
        "quality": quality,
        "selected": selected,
        "selectionReason": reason if selected else None,
        "audioAssetId": rec["asset_id"],
        "audioUrl": f"/v1/media/{rec['asset_id']}",
        "contribution": recording_contribution(rec, published_selection),
    }


def recording_contribution(rec: dict, published_selection: dict | None) -> str:
    """What became of a recording: used for the notes, compared to pick the clearest, or still waiting."""
    if published_selection and published_selection.get("recordingId") == rec["id"]:
        return "used"
    if rec.get("quality_json"):
        return "compared"
    return "waiting"


def serialize_retired_recording(rec: dict) -> dict:
    return {
        "id": rec["id"],
        "uploadedBy": rec["uploaded_by"],
        "fileName": rec["file_name"],
        "durationSec": rec["duration_sec"],
        "contribution": "compared",
        "removedAt": rec["discarded_at"],
    }


def serialize_photo(photo: dict, placed: dict | None = None) -> dict:
    """`placed` is the output of photos.place_photo. Without it, only the stored facts are returned."""
    placed = placed or {
        "placement": "manual" if photo.get("placement", "manual") == "manual" else "unplaced",
        "timestampSec": photo["timestamp_sec"] if photo.get("placement", "manual") == "manual" else None,
        "placedBy": None, "unplacedReason": None, "matchedSegmentId": None,
        "relatedNoteId": None, "relatedNoteHeading": None,
    }
    return {
        "id": photo["id"],
        "fileName": photo["file_name"],
        "mimeType": photo["mime_type"],
        "timestampSec": placed["timestampSec"],
        "placement": placed["placement"],
        "placedBy": placed["placedBy"],
        "unplacedReason": placed["unplacedReason"],
        "matchedSegmentId": placed["matchedSegmentId"],
        "relatedNoteId": placed["relatedNoteId"],
        "relatedNoteHeading": placed["relatedNoteHeading"],
        "capturedAt": photo.get("captured_at"),
        "uploadedBy": photo.get("uploaded_by"),
        "caption": photo["caption"],
        "imageAssetId": photo["asset_id"],
        "imageUrl": f"/v1/media/{photo['asset_id']}",
        # The words an AI found on the board. None until it has been read. Shown as text, never as code.
        "boardStatus": photo.get("board_status"),
        "boardText": photo.get("board_text"),
    }


def placed_photos(lecture: dict, recs: list[dict], photos: list[dict]) -> list[dict]:
    """Photos with their timeline placement, in timeline order. Unplaced photos come last."""
    published = loads(lecture.get("selection_json")) or {}
    transcript = loads(lecture.get("transcript_json"))
    notes = loads(lecture.get("notes_json"))
    out = [
        serialize_photo(p, photos_mod.place_photo(p, recs, published.get("recordingId"), transcript, notes))
        for p in photos
    ]
    out.sort(key=lambda p: (p["timestampSec"] is None, p["timestampSec"] or 0.0))
    return out


def serialize_selection(lecture: dict) -> dict | None:
    published = loads(lecture.get("selection_json"))
    pending_id = lecture.get("pending_recording_id")
    if published is None and not pending_id:
        return None
    if published is None:
        return {
            "recordingId": None,
            "pendingRecordingId": pending_id,
            "mode": lecture.get("pending_mode"),
            "explanation": lecture.get("pending_explanation"),
        }
    return {
        "recordingId": published.get("recordingId"),
        "pendingRecordingId": pending_id,
        "mode": published.get("mode") if not pending_id else (lecture.get("pending_mode") or published.get("mode")),
        "explanation": published.get("explanation")
        if not pending_id
        else (lecture.get("pending_explanation") or published.get("explanation")),
    }


def serialize_lecture(
    db: Database,
    lecture: dict,
    *,
    export_available: bool,
    course_code: str,
    subject: dict | None = None,
    viewer: dict | None = None,
    include_review: bool = False,
    flags: dict | None = None,
) -> dict:
    recs = recordings_for(db, lecture["id"])
    photos = photos_for(db, lecture["id"])
    photos_out = placed_photos(lecture, recs, photos)
    job = None
    if lecture.get("current_job_id"):
        job = job_by_id(db, lecture["current_job_id"])
    if job is None:
        job = latest_job(db, lecture["id"])
    published = loads(lecture.get("selection_json"))
    export = (
        {
            "available": True,
            "sizeBytes": lecture.get("export_size_bytes"),
            "downloadPath": f"/v1/lectures/{lecture['id']}/export",
        }
        if export_available and lecture["revision"] >= 1
        else {"available": False, "sizeBytes": None, "downloadPath": None}
    )
    return {
        "id": lecture["id"],
        "classId": lecture["class_id"],
        "courseCode": subject["code"] if subject else course_code,
        "courseId": lecture.get("subject_id"),
        "courseTitle": subject["title"] if subject else None,
        "subjectId": lecture.get("subject_id"),
        "subjectCode": subject["code"] if subject else course_code,
        "subjectTitle": subject["title"] if subject else None,
        "viewer": viewer,
        "publishedAt": lecture.get("published_at"),
        "publishedBy": lecture.get("published_by"),
        "markers": loads(lecture.get("markers_json")) or [],
        "flags": flags,
        "reviewPending": draft_for(lecture) is not None,
        "review": review_summary(draft_for(lecture)) if include_review else None,
        "title": lecture["title"],
        "lectureDate": lecture["lecture_date"],
        "status": lecture["status"],
        "revision": lecture["revision"],
        "createdAt": lecture["created_at"],
        "updatedAt": lecture["updated_at"],
        "error": loads(lecture.get("error_json")),
        "job": serialize_job(job),
        "recordings": [serialize_recording(r, published) for r in recs],
        "retiredRecordings": [serialize_retired_recording(r) for r in retired_recordings_for(db, lecture["id"])],
        "selection": serialize_selection(lecture),
        "cleanup": loads(lecture.get("cleanup_json")),
        "transcript": loads(lecture.get("transcript_json")),
        "notes": loads(lecture.get("notes_json")),
        "photos": photos_out,
        "graphs": placed_graphs(db, lecture, photos_out),
        "questions": loads(lecture.get("questions_json")) or [],
        "export": export,
    }
