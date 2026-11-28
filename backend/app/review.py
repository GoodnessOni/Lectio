"""Unclear-audio markers and the editor review draft.

A marker points at one transcript segment whose audio an editor should check before the notes
are trusted. Markers come from the transcription itself (low confidence or probably no speech)
and from editors. Nothing here invents text: a marker only flags, it never rewrites.
"""

from __future__ import annotations

import re
from typing import Any

LOW_CONFIDENCE = 0.55
NO_SPEECH_ABOVE = 0.6
MAX_MARKERS = 200
MAX_NOTE = 280
REASONS = ("low_confidence", "no_speech", "inaudible_text", "manual")
_INAUDIBLE = re.compile(r"\[(?:inaudible|unclear|crosstalk)[^\]]*\]|\((?:inaudible|unclear)[^)]*\)", re.I)


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def detect_unclear(transcript: dict) -> list[dict]:
    """Automatic markers from segment confidence. Segments with no confidence data are not flagged."""
    markers: list[dict] = []
    for segment in transcript.get("segments") or []:
        reason = None
        confidence = segment.get("confidence")
        no_speech = segment.get("noSpeechProb")
        if isinstance(confidence, (int, float)) and confidence < LOW_CONFIDENCE:
            reason = "low_confidence"
        elif isinstance(no_speech, (int, float)) and no_speech > NO_SPEECH_ABOVE:
            reason = "no_speech"
        elif _INAUDIBLE.search(segment.get("text") or ""):
            reason = "inaudible_text"
        if reason is None:
            continue
        markers.append(
            {
                "segmentId": segment["id"],
                "startSec": segment["startSec"],
                "endSec": segment["endSec"],
                "reason": reason,
                "source": "auto",
                "note": "",
            }
        )
        if len(markers) >= MAX_MARKERS:
            break
    return number_markers(markers)


def number_markers(markers: list[dict]) -> list[dict]:
    numbered = []
    for index, marker in enumerate(markers, start=1):
        numbered.append({"id": f"mk_{index:03d}", **{k: v for k, v in marker.items() if k != "id"}})
    return numbered


def apply_marker_edits(items: Any, transcript: dict, existing: list[dict]) -> list[dict]:
    """Replace the marker list with an editor's version.

    Each item is {segmentId, note?, id?}. An item that matches an existing marker keeps its reason
    and source, so an editor can see what was automatic. Anything else is a manual marker. At most
    one marker per segment. Unknown segment ids are refused.
    """
    from .errors import AppError

    if not isinstance(items, list):
        raise AppError(400, "invalid_request", "markers must be a list.")
    if len(items) > MAX_MARKERS:
        raise AppError(400, "invalid_request", f"At most {MAX_MARKERS} markers are allowed.")
    segments = {seg["id"]: seg for seg in transcript.get("segments") or []}
    by_id = {m["id"]: m for m in existing}
    by_segment = {m["segmentId"]: m for m in existing}
    seen: set[str] = set()
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            raise AppError(400, "invalid_request", "Each marker must be an object.")
        segment_id = item.get("segmentId")
        if segment_id not in segments:
            raise AppError(400, "invalid_request", "A marker points at a segment that does not exist.")
        if segment_id in seen:
            raise AppError(400, "invalid_request", "Only one marker is allowed for each segment.")
        seen.add(segment_id)
        note = _clip(item.get("note"), MAX_NOTE)
        previous = by_id.get(item.get("id")) or by_segment.get(segment_id)
        segment = segments[segment_id]
        out.append(
            {
                "segmentId": segment_id,
                "startSec": segment["startSec"],
                "endSec": segment["endSec"],
                "reason": previous["reason"] if previous and previous["segmentId"] == segment_id else "manual",
                "source": previous["source"] if previous and previous["segmentId"] == segment_id else "editor",
                "note": note,
            }
        )
    out.sort(key=lambda m: (m["startSec"], m["segmentId"]))
    return number_markers(out)


def review_summary(draft: dict | None) -> dict | None:
    if not draft:
        return None
    return {
        "available": True,
        "createdAt": draft["createdAt"],
        "baseRevision": draft["baseRevision"],
        "revision": draft["revision"],
        "recordingId": draft["selection"]["recordingId"],
        "markerCount": len(draft["markers"]),
        "sectionCount": len(draft["notes"]["sections"]),
        "questionCount": len(draft["questions"]),
    }


def review_detail(draft: dict | None, published_revision: int) -> dict | None:
    if not draft:
        return None
    return {
        **review_summary(draft),
        "publishedRevision": published_revision,
        "selection": draft["selection"],
        "cleanup": draft["cleanup"],
        "transcript": draft["transcript"],
        "notes": draft["notes"],
        "questions": draft["questions"],
        "markers": draft["markers"],
        "reasons": {
            "low_confidence": "The transcription was not confident about this passage.",
            "no_speech": "This passage may contain no clear speech.",
            "inaudible_text": "The transcript says this passage was unclear.",
            "manual": "An editor flagged this passage.",
        },
    }
