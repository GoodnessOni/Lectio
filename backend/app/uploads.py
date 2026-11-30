"""Resumable, chunked upload sessions.

A session is a `.part` file plus a small `.json` sidecar under `<data_dir>/uploads`.
The part file's size on disk is the single source of truth for how many bytes have
arrived, so a client can always ask and resume from there. Nothing here touches the
database; a finished upload is handed to the normal recording path by the caller.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .ids import new_id

_SAFE_ID = re.compile(r"^upl_[A-Za-z0-9]+$")


@dataclass(frozen=True)
class UploadSession:
    id: str
    class_id: str
    lecture_id: str
    uploaded_by: str
    file_name: str
    size_bytes: int
    created_at: float
    received_bytes: int


class UploadStore:
    def __init__(self, root: Path, ttl_sec: int):
        self.root = root
        self.ttl_sec = ttl_sec
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def valid_id(upload_id: str) -> bool:
        return bool(_SAFE_ID.fullmatch(upload_id or ""))

    def part_path(self, upload_id: str) -> Path:
        return self.root / f"{upload_id}.part"

    def _meta(self, upload_id: str) -> Path:
        return self.root / f"{upload_id}.json"

    def create(
        self, class_id: str, lecture_id: str, uploaded_by: str, file_name: str, size_bytes: int
    ) -> UploadSession:
        upload_id = new_id("upl")
        meta = {
            "id": upload_id,
            "classId": class_id,
            "lectureId": lecture_id,
            "uploadedBy": uploaded_by,
            "fileName": file_name,
            "sizeBytes": size_bytes,
            "createdAt": time.time(),
        }
        self.part_path(upload_id).touch()
        self._meta(upload_id).write_text(json.dumps(meta), encoding="utf-8")
        session = self.get(upload_id)
        assert session is not None
        return session

    def get(self, upload_id: str) -> UploadSession | None:
        if not self.valid_id(upload_id):
            return None
        try:
            meta = json.loads(self._meta(upload_id).read_text(encoding="utf-8"))
            received = self.part_path(upload_id).stat().st_size
        except (OSError, ValueError):
            return None
        return UploadSession(
            id=meta["id"],
            class_id=meta["classId"],
            lecture_id=meta["lectureId"],
            uploaded_by=meta["uploadedBy"],
            file_name=meta["fileName"],
            size_bytes=int(meta["sizeBytes"]),
            created_at=float(meta["createdAt"]),
            received_bytes=received,
        )

    def open_sessions_for(self, lecture_id: str) -> int:
        count = 0
        for meta_path in self.root.glob("upl_*.json"):
            session = self.get(meta_path.stem)
            if session and session.lecture_id == lecture_id:
                count += 1
        return count

    def open_sessions(self, lecture_id: str) -> list[UploadSession]:
        found = []
        for meta_path in self.root.glob("upl_*.json"):
            session = self.get(meta_path.stem)
            if session and session.lecture_id == lecture_id:
                found.append(session)
        return found

    def discard(self, upload_id: str) -> None:
        if not self.valid_id(upload_id):
            return
        for path in (self.part_path(upload_id), self._meta(upload_id)):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def purge_expired(self) -> int:
        removed = 0
        now = time.time()
        for meta_path in list(self.root.glob("upl_*.json")):
            session = self.get(meta_path.stem)
            if session is None or now - session.created_at > self.ttl_sec:
                self.discard(meta_path.stem)
                removed += 1
        for part in self.root.glob("upl_*.part"):
            if not self._meta(part.stem).exists():
                try:
                    part.unlink()
                except OSError:
                    pass
        return removed
