"""Board photo placement.

A photo is placed on the lecture timeline in one of three ways:

* manual: a person typed the moment, and that always wins;
* matched: the time the photo was taken, compared with when the recording began;
* unplaced: neither is known or the match falls outside the recording. We never guess.

Nothing here reads the picture itself. Reading the board with AI is planned, not built.
"""

from __future__ import annotations

import re
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path

# A photo taken a little before the recording started or after it ended still belongs to the lecture.
SLACK_SEC = 60.0
# A phone clock that is more than a day away from the recording is not a match.
_MAX_EXIF_READ = 256 * 1024

_DT = re.compile(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_OFFSET = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def _ascii(data: bytes, start: int, count: int) -> str | None:
    if start < 0 or count <= 0 or start + count > len(data):
        return None
    return data[start : start + count].split(b"\x00", 1)[0].decode("ascii", "ignore").strip()


def read_exif_time(path: Path) -> tuple[datetime, int | None] | None:
    """Return (naive local capture time, UTC offset in minutes or None) from a JPEG, or None."""
    try:
        with path.open("rb") as handle:
            head = handle.read(_MAX_EXIF_READ)
    except OSError:
        return None
    if head[:2] != b"\xff\xd8":
        return None
    pos = 2
    tiff = None
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            break
        marker = head[pos + 1]
        if marker in (0xD9, 0xDA):
            break
        if marker == 0xFF:
            pos += 1
            continue
        length = struct.unpack(">H", head[pos + 2 : pos + 4])[0]
        body = head[pos + 4 : pos + 2 + length]
        if marker == 0xE1 and body[:6] == b"Exif\x00\x00":
            tiff = body[6:]
            break
        pos += 2 + length
    if not tiff or len(tiff) < 8:
        return None
    endian = "<" if tiff[:2] == b"II" else ">" if tiff[:2] == b"MM" else None
    if endian is None:
        return None

    def u16(at: int) -> int | None:
        return struct.unpack(endian + "H", tiff[at : at + 2])[0] if 0 <= at and at + 2 <= len(tiff) else None

    def u32(at: int) -> int | None:
        return struct.unpack(endian + "I", tiff[at : at + 4])[0] if 0 <= at and at + 4 <= len(tiff) else None

    def read_ifd(offset: int | None) -> dict[int, tuple[int, int, int]]:
        entries: dict[int, tuple[int, int, int]] = {}
        if offset is None:
            return entries
        count = u16(offset)
        if count is None or count > 512:
            return entries
        for index in range(count):
            at = offset + 2 + index * 12
            tag, kind, num, value_at = u16(at), u16(at + 2), u32(at + 4), at + 8
            if tag is None or kind is None or num is None:
                break
            entries[tag] = (kind, num, value_at)
        return entries

    def text(entry: tuple[int, int, int] | None) -> str | None:
        if not entry or entry[0] != 2:
            return None
        _kind, num, value_at = entry
        start = value_at if num <= 4 else u32(value_at)
        return _ascii(tiff, start if start is not None else -1, num)

    ifd0 = read_ifd(u32(4))
    exif_ptr = ifd0.get(0x8769)
    exif = read_ifd(u32(exif_ptr[2])) if exif_ptr else {}
    stamp = text(exif.get(0x9003)) or text(exif.get(0x9004)) or text(ifd0.get(0x0132))
    match = _DT.match(stamp or "")
    if not match:
        return None
    try:
        naive = datetime(*(int(part) for part in match.groups()))
    except ValueError:
        return None
    offset_minutes = None
    off = _OFFSET.match(text(exif.get(0x9011)) or "")
    if off:
        offset_minutes = (1 if off.group(1) == "+" else -1) * (int(off.group(2)) * 60 + int(off.group(3)))
    return naive, offset_minutes


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def capture_time(
    exif: tuple[datetime, int | None] | None, client_iso: str | None, tz_offset_min: int | None
) -> tuple[datetime | None, str | None]:
    """Choose the best capture time (UTC) and say where it came from: 'exif', 'device' or None."""
    if exif is not None:
        naive, offset = exif
        minutes = offset if offset is not None else tz_offset_min
        if minutes is not None:
            return (naive - timedelta(minutes=minutes)).replace(tzinfo=timezone.utc), "exif"
    device = parse_iso(client_iso)
    if device is not None:
        return device, "device"
    return None, None


def _reference_recording(recordings: list[dict], published_recording_id: str | None) -> dict | None:
    timed = [r for r in recordings if r.get("started_at")]
    if not timed:
        return None
    if published_recording_id:
        for rec in timed:
            if rec["id"] == published_recording_id:
                return rec
    for rec in timed:
        if rec.get("selected"):
            return rec
    return timed[0]


def _nearest_segment(transcript: dict | None, at: float) -> dict | None:
    segments = (transcript or {}).get("segments") or []
    if not segments:
        return None
    for seg in segments:
        if seg["startSec"] <= at < seg["endSec"]:
            return seg
    return min(segments, key=lambda seg: min(abs(seg["startSec"] - at), abs(seg["endSec"] - at)))


def _related_note(notes: dict | None, transcript: dict | None, at: float) -> dict | None:
    sections = (notes or {}).get("sections") or []
    segments = {seg["id"]: seg for seg in (transcript or {}).get("segments") or []}
    best, best_gap = None, None
    for note in sections:
        for sid in note.get("sourceSegmentIds") or []:
            seg = segments.get(sid)
            if seg is None:
                continue
            gap = 0.0 if seg["startSec"] <= at < seg["endSec"] else min(abs(seg["startSec"] - at), abs(seg["endSec"] - at))
            if best_gap is None or gap < best_gap:
                best, best_gap = note, gap
    # A note whose nearest source is over two minutes away is not "related".
    return best if best is not None and best_gap is not None and best_gap <= 120 else None


def place_photo(
    photo: dict,
    recordings: list[dict],
    published_recording_id: str | None,
    transcript: dict | None,
    notes: dict | None,
) -> dict:
    """Work out where a photo sits on the timeline right now."""
    result = {
        "placement": "unplaced",
        "timestampSec": None,
        "placedBy": None,
        "unplacedReason": None,
    }
    if photo.get("placement", "manual") == "manual":
        result.update(placement="manual", timestampSec=float(photo["timestamp_sec"]), placedBy="person")
    else:
        taken = parse_iso(photo.get("captured_at"))
        if taken is None:
            result["unplacedReason"] = "no_time"
        else:
            ref = _reference_recording(recordings, published_recording_id)
            started = parse_iso(ref["started_at"]) if ref else None
            if ref is None or started is None:
                result["unplacedReason"] = "no_recording_start"
            else:
                offset = (taken - started).total_seconds()
                duration = float(ref["duration_sec"])
                if -SLACK_SEC <= offset <= duration + SLACK_SEC:
                    result.update(
                        placement="matched",
                        timestampSec=round(min(max(offset, 0.0), duration), 1),
                        placedBy=photo.get("capture_source") or "device",
                    )
                else:
                    result["unplacedReason"] = "outside_recording"
    at = result["timestampSec"]
    seg = _nearest_segment(transcript, at) if at is not None else None
    note = _related_note(notes, transcript, at) if at is not None else None
    result["matchedSegmentId"] = seg["id"] if seg else None
    result["relatedNoteId"] = note["id"] if note else None
    result["relatedNoteHeading"] = note["heading"] if note else None
    return result


def place_at(at: float | None, transcript: dict | None, notes: dict | None) -> dict:
    """The transcript segment and note nearest a moment, for anything that sits on the timeline."""
    seg = _nearest_segment(transcript, at) if at is not None else None
    note = _related_note(notes, transcript, at) if at is not None else None
    return {
        "matchedSegmentId": seg["id"] if seg else None,
        "relatedNoteId": note["id"] if note else None,
        "relatedNoteHeading": note["heading"] if note else None,
    }
