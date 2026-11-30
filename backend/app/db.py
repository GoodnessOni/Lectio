"""SQLite persistence with a schema version table and a process write lock."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS classes (
    id TEXT PRIMARY KEY,
    course_code TEXT NOT NULL,
    title TEXT NOT NULL,
    invite_token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS members (
    class_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (class_id, display_name),
    FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS lectures (
    id TEXT PRIMARY KEY,
    class_id TEXT NOT NULL,
    title TEXT NOT NULL,
    lecture_date TEXT NOT NULL,
    status TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error_json TEXT,
    current_job_id TEXT,
    selection_json TEXT,
    cleanup_json TEXT,
    transcript_json TEXT,
    notes_json TEXT,
    questions_json TEXT,
    pending_recording_id TEXT,
    pending_mode TEXT,
    pending_explanation TEXT,
    export_size_bytes INTEGER,
    FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    lecture_id TEXT NOT NULL,
    uploaded_by TEXT NOT NULL,
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    size_bytes INTEGER NOT NULL,
    quality_json TEXT,
    selected INTEGER NOT NULL DEFAULT 0,
    selection_reason TEXT,
    asset_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sort_index INTEGER NOT NULL,
    FOREIGN KEY (lecture_id) REFERENCES lectures(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,
    lecture_id TEXT NOT NULL,
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    timestamp_sec REAL NOT NULL,
    caption TEXT,
    asset_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (lecture_id) REFERENCES lectures(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    class_id TEXT NOT NULL,
    lecture_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    lecture_id TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    revision INTEGER NOT NULL,
    target_recording_id TEXT,
    error_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (lecture_id) REFERENCES lectures(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_lectures_class ON lectures(class_id);
CREATE INDEX IF NOT EXISTS idx_recordings_lecture ON recordings(lecture_id);
CREATE INDEX IF NOT EXISTS idx_photos_lecture ON photos(lecture_id);
CREATE INDEX IF NOT EXISTS idx_jobs_lecture ON jobs(lecture_id);
CREATE INDEX IF NOT EXISTS idx_assets_class ON assets(class_id);
"""


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    if column not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migrate_v2(conn: sqlite3.Connection) -> None:
    """Class > Subject > Lesson, and member roles.

    Existing data is kept. Each existing class gets one subject built from its own course code
    and title, and every existing lecture moves into it. The member who joined first becomes the
    owner. Everyone else stays a member. Existing members have no personal token yet, so the
    first person to join again with that name claims it.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS subjects ("
        "id TEXT PRIMARY KEY, class_id TEXT NOT NULL, code TEXT NOT NULL, title TEXT NOT NULL, "
        "created_by TEXT, created_at TEXT NOT NULL, "
        "FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE CASCADE)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subjects_class ON subjects(class_id)")
    _add_column(conn, "lectures", "subject_id", "TEXT")
    _add_column(conn, "members", "role", "TEXT NOT NULL DEFAULT 'member'")
    _add_column(conn, "members", "member_token", "TEXT")
    _add_column(conn, "members", "claimed_at", "TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_members_token ON members(member_token) "
        "WHERE member_token IS NOT NULL"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lectures_subject ON lectures(subject_id)")
    from .ids import new_id, utc_now

    for cls in conn.execute("SELECT id, course_code, title, created_at FROM classes").fetchall():
        first = conn.execute(
            "SELECT display_name FROM members WHERE class_id = ? ORDER BY created_at ASC, rowid ASC LIMIT 1",
            (cls["id"],),
        ).fetchone()
        subject = conn.execute(
            "SELECT id FROM subjects WHERE class_id = ? ORDER BY created_at ASC, rowid ASC LIMIT 1",
            (cls["id"],),
        ).fetchone()
        subject_id = subject["id"] if subject else new_id("sub")
        if subject is None:
            conn.execute(
                "INSERT INTO subjects(id, class_id, code, title, created_by, created_at) VALUES (?,?,?,?,?,?)",
                (subject_id, cls["id"], cls["course_code"], cls["title"],
                 first["display_name"] if first else None, cls["created_at"] or utc_now()),
            )
        conn.execute(
            "UPDATE lectures SET subject_id = ? WHERE class_id = ? AND subject_id IS NULL",
            (subject_id, cls["id"]),
        )
        if first:
            conn.execute(
                "UPDATE members SET role = 'owner' WHERE class_id = ? AND display_name = ? "
                "AND NOT EXISTS (SELECT 1 FROM members WHERE class_id = ? AND role = 'owner')",
                (cls["id"], first["display_name"], cls["id"]),
            )


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """Editor review: a held draft, published markers, and who published when.

    A job can now stop at review instead of publishing. The draft lives on the lecture, so the
    published pack is never touched until an editor publishes.
    """
    _add_column(conn, "jobs", "review", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "lectures", "draft_json", "TEXT")
    _add_column(conn, "lectures", "markers_json", "TEXT")
    _add_column(conn, "lectures", "published_at", "TEXT")
    _add_column(conn, "lectures", "published_by", "TEXT")
    conn.execute("UPDATE lectures SET published_at = updated_at WHERE revision >= 1 AND published_at IS NULL")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """Note flags: a member reports a published note, an editor closes the flag."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS flags ("
        "id TEXT PRIMARY KEY, lecture_id TEXT NOT NULL, class_id TEXT NOT NULL, note_id TEXT NOT NULL, "
        "note_heading TEXT, revision INTEGER NOT NULL, created_by TEXT NOT NULL, reason TEXT NOT NULL, "
        "comment TEXT, status TEXT NOT NULL DEFAULT 'open', outcome TEXT, resolved_by TEXT, "
        "resolved_at TEXT, resolution_note TEXT, created_at TEXT NOT NULL, "
        "FOREIGN KEY (lecture_id) REFERENCES lectures(id) ON DELETE CASCADE)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_flags_lecture ON flags(lecture_id, status)")


def _migrate_v5(conn: sqlite3.Connection) -> None:
    """Board photo matching: when a recording began, and how each photo got its place."""
    _add_column(conn, "recordings", "started_at", "TEXT")
    _add_column(conn, "photos", "uploaded_by", "TEXT")
    _add_column(conn, "photos", "captured_at", "TEXT")
    _add_column(conn, "photos", "capture_source", "TEXT")
    # Every photo that exists today has a time a person typed.
    _add_column(conn, "photos", "placement", "TEXT NOT NULL DEFAULT 'manual'")


def _migrate_v6(conn: sqlite3.Connection) -> None:
    """Class invitation can be replaced or cancelled. Every existing invitation stays active."""
    _add_column(conn, "classes", "invite_active", "INTEGER NOT NULL DEFAULT 1")
    _add_column(conn, "classes", "invite_changed_at", "TEXT")
    _add_column(conn, "classes", "invite_changed_by", "TEXT")


def _migrate_v7(conn: sqlite3.Connection) -> None:
    """GraphSense: graphs made from typed numbers, each with a pre-rendered sound and a description."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graphs ("
        "id TEXT PRIMARY KEY, lecture_id TEXT NOT NULL, photo_id TEXT, title TEXT NOT NULL, "
        "x_label TEXT, y_label TEXT, points_json TEXT NOT NULL, note TEXT, timestamp_sec REAL, "
        "summary TEXT NOT NULL, asset_id TEXT NOT NULL, sound_duration_sec REAL NOT NULL, "
        "created_by TEXT NOT NULL, created_at TEXT NOT NULL, "
        "FOREIGN KEY (lecture_id) REFERENCES lectures(id) ON DELETE CASCADE)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_graphs_lecture ON graphs(lecture_id)")


MIGRATIONS = [
    (2, _migrate_v2), (3, _migrate_v3), (4, _migrate_v4), (5, _migrate_v5), (6, _migrate_v6), (7, _migrate_v7),
]


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None is autocommit. Critical sections use explicit BEGIN IMMEDIATE.
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


class QueryResult:
    """Snapshot of rows taken while the connection lock was held."""

    def __init__(self, rows: list[sqlite3.Row]):
        self._rows = list(rows)

    def fetchone(self) -> sqlite3.Row | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[sqlite3.Row]:
        return list(self._rows)


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.write_lock = threading.RLock()
        self._conn = _connect(path)
        self.migrate()

    def close(self) -> None:
        with self.write_lock:
            self._conn.close()

    def migrate(self) -> None:
        """Create the base schema, then apply each numbered step above the stored version."""
        from .ids import utc_now

        with self.write_lock:
            self._conn.executescript(SCHEMA)
            row = self._conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone()
            current = row["version"] if row else 0
            if row is None:
                self._conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (1, utc_now()),
                )
                current = 1
            for version, step in MIGRATIONS:
                if current >= version:
                    continue
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    step(self._conn)
                    self._conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                        (version, utc_now()),
                    )
                    self._conn.execute("COMMIT")
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    raise
                current = version

    def execute(self, sql: str, params: Iterable[Any] = ()) -> "QueryResult":
        # Fetch immediately so no cursor is used after the connection lock is released.
        with self.write_lock:
            cur = self._conn.execute(sql, tuple(params))
            if cur.description is None:
                return QueryResult([])
            return QueryResult(cur.fetchall())

    def executemany(self, sql: str, seq: Iterable[Iterable[Any]]) -> "QueryResult":
        with self.write_lock:
            cur = self._conn.executemany(sql, seq)
            if cur.description is None:
                return QueryResult([])
            return QueryResult(cur.fetchall())

    def commit(self) -> None:
        # Autocommit mode: kept for compatibility. Critical sections use COMMIT.
        with self.write_lock:
            try:
                self._conn.execute("COMMIT")
            except sqlite3.OperationalError:
                pass

    def immediate(self):
        return ImmediateTx(self)


class ImmediateTx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self) -> Database:
        self.db.write_lock.acquire()
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.db.execute("COMMIT")
            else:
                self.db.execute("ROLLBACK")
        finally:
            self.db.write_lock.release()


def dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(value: str | None) -> Any:
    if value is None:
        return None
    return json.loads(value)
