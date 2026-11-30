"""Keep the clearest recordings of a lesson and let the rest go.

Anyone in a class can add a recording of a lecture. Lectio compares them all. Once a pick has been
published, the clearest few (settings.keep_recordings) stay and the others are removed from storage
after a grace window, so a student can still choose another one in the meantime. The recording that was
published, a recording waiting for review, and one a job is working on are never removed. A removed
recording leaves only its record, so its contributor can still be told that it helped.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from . import store
from .config import Settings
from .db import Database, loads
from .ids import utc_now

log = logging.getLogger("lectio.retention")


def _later(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _protected(db: Database, lecture: dict) -> set[str]:
    keep: set[str] = set()
    published = loads(lecture.get("selection_json")) or {}
    for key in ("recordingId", "pendingRecordingId"):
        if published.get(key):
            keep.add(published[key])
    if lecture.get("pending_recording_id"):
        keep.add(lecture["pending_recording_id"])
    draft = store.draft_for(lecture) or {}
    chosen = (draft.get("selection") or {}).get("recordingId")
    if chosen:
        keep.add(chosen)
    latest = store.latest_job(db, lecture["id"])
    if latest and latest.get("target_recording_id") and store.job_is_active(latest):
        keep.add(latest["target_recording_id"])
    return keep


def sweep_lecture(db: Database, media, settings: Settings, lecture_id: str) -> int:
    """Mark recordings that are not among the clearest, and remove those past their grace window."""
    lecture = store.lecture_by_id(db, lecture_id)
    if lecture is None or not loads(lecture.get("selection_json")):
        return 0  # nothing is final until a pick has been published
    recs = store.recordings_for(db, lecture_id)
    scored = [r for r in recs if r.get("quality_json")]
    if not scored:
        return 0
    protected = _protected(db, lecture)

    def rank(rec: dict):
        return (-float(loads(rec["quality_json"]).get("score", 0)), rec["sort_index"])

    kept = set(protected)
    for rec in sorted(scored, key=rank):
        if len(kept) >= max(settings.keep_recordings, len(protected)):
            break
        kept.add(rec["id"])
    now = utc_now()
    doomed: list[tuple[str, str]] = []
    with db.immediate():
        for rec in scored:
            if rec["id"] in kept:
                if rec.get("discard_after"):
                    db.execute("UPDATE recordings SET discard_after = NULL WHERE id = ?", (rec["id"],))
                continue
            due = rec.get("discard_after")
            if due is None:
                due = _later(settings.recording_grace_min)
                db.execute("UPDATE recordings SET discard_after = ? WHERE id = ?", (due, rec["id"]))
            if due <= now:
                asset = store.asset_by_id(db, rec["asset_id"])
                db.execute("UPDATE recordings SET discarded_at = ?, discard_after = NULL WHERE id = ?", (now, rec["id"]))
                if asset is not None:
                    db.execute("DELETE FROM assets WHERE id = ?", (asset["id"],))
                    doomed.append((rec["id"], asset["rel_path"]))
    for rec_id, rel in doomed:
        try:
            media.delete(rel)
        except Exception:  # a file that cannot be deleted now is retried never; log and move on
            log.warning("could not remove recording file for %s", rec_id)
    if doomed:
        log.info("lecture %s: removed %d compared recordings", lecture_id, len(doomed))
    return len(doomed)


def sweep_all(db: Database, media, settings: Settings) -> int:
    rows = db.execute(
        "SELECT DISTINCT lecture_id FROM recordings WHERE quality_json IS NOT NULL AND discarded_at IS NULL"
    ).fetchall()
    return sum(sweep_lecture(db, media, settings, r["lecture_id"]) for r in rows)
