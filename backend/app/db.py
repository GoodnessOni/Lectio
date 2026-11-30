"""Persistence with a schema version table and a process write lock.

Two engines share one small interface (execute, executemany, immediate, migrate):

* SQLite (the default), a single file under the data directory.
* PostgreSQL, selected by DATABASE_URL (for example a Supabase project).

The SQL in store.py is written once, in the subset both engines understand, with ? as the
placeholder. The Postgres engine rewrites ? to %s and a few type names before sending a statement.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("lectio.db")

SCHEMA_VERSION = 11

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


def _dialect(conn: Any) -> str:
    """A raw sqlite3 connection has no dialect attribute, so it means sqlite."""
    return getattr(conn, "dialect", "sqlite")


def _columns(conn: Any, table: str) -> set[str]:
    if _dialect(conn) == "postgres":
        rows = conn.execute(
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?",
            (table,),
        ).fetchall()
        return {row["name"] for row in rows}
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column(conn: Any, table: str, column: str, ddl: str) -> None:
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



def _migrate_v8(conn: Any) -> None:
    """Class > Courses. A class is a student group with a name; each course has its own weekly times.

    The classes table keeps its `title` column, which is now the class name, and its `course_code`
    column, which is only read for old data. The subjects table is the course table: it gains
    units and lecturer. Weekly times live in course_slots. Every class that has no course yet gets
    one built from its old course code and title, so no lecture is left without a course.
    """
    _add_column(conn, "classes", "level", "TEXT")
    _add_column(conn, "classes", "department", "TEXT")
    _add_column(conn, "classes", "session", "TEXT")
    _add_column(conn, "subjects", "units", "INTEGER")
    _add_column(conn, "subjects", "lecturer", "TEXT")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS course_slots ("
        "id TEXT PRIMARY KEY, course_id TEXT NOT NULL, class_id TEXT NOT NULL, day TEXT NOT NULL, "
        "start_time TEXT NOT NULL, end_time TEXT NOT NULL, venue TEXT, created_at TEXT NOT NULL, "
        "FOREIGN KEY (course_id) REFERENCES subjects(id) ON DELETE CASCADE)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_course_slots_course ON course_slots(course_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_course_slots_class ON course_slots(class_id)")
    from .ids import new_id, utc_now

    for cls in conn.execute(
        "SELECT id, course_code, title, created_at FROM classes "
        "WHERE NOT EXISTS (SELECT 1 FROM subjects WHERE subjects.class_id = classes.id)"
    ).fetchall():
        course_id = new_id("sub")
        conn.execute(
            "INSERT INTO subjects(id, class_id, code, title, created_by, created_at) VALUES (?,?,?,?,?,?)",
            (course_id, cls["id"], cls["course_code"] or "Course", cls["title"], None, cls["created_at"] or utc_now()),
        )
        conn.execute(
            "UPDATE lectures SET subject_id = ? WHERE class_id = ? AND subject_id IS NULL",
            (course_id, cls["id"]),
        )


def _migrate_v9(conn: Any) -> None:
    """Optional accounts, devices and member progress.

    A member may be linked to an account (Supabase Auth user). One account holds at most one live
    membership per class: a second device member for the same class is merged into the first and
    kept only as a pointer (merged_into). devices counts how many phones an account uses, and
    device_tokens lists the member tokens a device holds so a lost phone can be cut off.
    Nothing here changes how joining works: a link still creates a plain member with no sign-in.
    """
    _add_column(conn, "members", "account_id", "TEXT")
    _add_column(conn, "members", "linked_at", "TEXT")
    _add_column(conn, "members", "merged_into", "TEXT")
    _add_column(conn, "members", "signin_due_at", "TEXT")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS accounts ("
        "id TEXT PRIMARY KEY, auth_user_id TEXT NOT NULL UNIQUE, email TEXT, name TEXT, "
        "created_at TEXT NOT NULL, last_login_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS devices ("
        "id TEXT PRIMARY KEY, account_id TEXT NOT NULL, device_key TEXT NOT NULL, label TEXT, "
        "created_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, revoked_at TEXT, "
        "UNIQUE (account_id, device_key), "
        "FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS device_tokens ("
        "token TEXT PRIMARY KEY, device_id TEXT NOT NULL, class_id TEXT NOT NULL, "
        "display_name TEXT NOT NULL, created_at TEXT NOT NULL, "
        "FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE, "
        "FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE CASCADE)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_device_tokens_device ON device_tokens(device_id)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS member_progress ("
        "class_id TEXT NOT NULL, display_name TEXT NOT NULL, kind TEXT NOT NULL, item_key TEXT NOT NULL, "
        "value_json TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "PRIMARY KEY (class_id, display_name, kind, item_key), "
        "FOREIGN KEY (class_id, display_name) REFERENCES members(class_id, display_name) ON DELETE CASCADE)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_members_account_class ON members(account_id, class_id) "
        "WHERE account_id IS NOT NULL AND merged_into IS NULL"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_members_account ON members(account_id)")


def _migrate_v10(conn: Any) -> None:
    _add_column(conn, "recordings", "discard_after", "TEXT")
    _add_column(conn, "recordings", "discarded_at", "TEXT")


def _migrate_v11(conn: Any) -> None:
    """Reading a board photo with AI: the words found, and whether it worked."""
    _add_column(conn, "photos", "board_text", "TEXT")
    _add_column(conn, "photos", "board_status", "TEXT")
    _add_column(conn, "photos", "board_read_at", "TEXT")


MIGRATIONS = [
    (2, _migrate_v2), (3, _migrate_v3), (4, _migrate_v4), (5, _migrate_v5), (6, _migrate_v6), (7, _migrate_v7),
    (8, _migrate_v8), (9, _migrate_v9), (10, _migrate_v10), (11, _migrate_v11),
]


class QueryResult:
    """Snapshot of rows taken while the connection lock was held."""

    def __init__(self, rows: list[Any]):
        self._rows = list(rows)

    def fetchone(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return list(self._rows)


class _BaseDatabase:
    """Shared behaviour. An engine supplies _run, _begin, _commit, _rollback and _apply_schema."""

    dialect = "sqlite"

    def __init__(self) -> None:
        self.write_lock = threading.RLock()

    # -- engine hooks --
    def _run(self, sql: str, params: tuple) -> list[Any]:
        raise NotImplementedError

    def _run_many(self, sql: str, seq: list[tuple]) -> None:
        raise NotImplementedError

    def _begin(self) -> None:
        raise NotImplementedError

    def _commit(self) -> None:
        raise NotImplementedError

    def _rollback(self) -> None:
        raise NotImplementedError

    def _apply_schema(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    # -- shared --
    def migrate(self) -> None:
        """Create the base schema, then apply each numbered step above the stored version."""
        from .ids import utc_now

        with self.write_lock:
            self._apply_schema()
            row = self.execute("SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1").fetchone()
            current = row["version"] if row else 0
            if row is None:
                self.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (1, utc_now()))
                current = 1
            for version, step in MIGRATIONS:
                if current >= version:
                    continue
                self._begin()
                try:
                    step(self._migration_conn())
                    self.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, utc_now())
                    )
                    self._commit()
                except BaseException:
                    self._rollback()
                    raise
                current = version

    def _migration_conn(self) -> Any:
        return self

    def execute(self, sql: str, params: Iterable[Any] = ()) -> "QueryResult":
        # Fetch immediately so no cursor is used after the connection lock is released.
        with self.write_lock:
            return QueryResult(self._run(sql, tuple(params)))

    def executemany(self, sql: str, seq: Iterable[Iterable[Any]]) -> "QueryResult":
        with self.write_lock:
            self._run_many(sql, [tuple(item) for item in seq])
            return QueryResult([])

    def commit(self) -> None:
        # Autocommit mode: kept for compatibility. Critical sections use COMMIT.
        with self.write_lock:
            try:
                self._commit()
            except Exception:
                pass

    def immediate(self):
        return ImmediateTx(self)


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None is autocommit. Critical sections use explicit BEGIN IMMEDIATE.
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


class Database(_BaseDatabase):
    """SQLite engine."""

    dialect = "sqlite"

    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        self._conn = _connect(path)
        self.migrate()

    def close(self) -> None:
        with self.write_lock:
            self._conn.close()

    def _run(self, sql: str, params: tuple) -> list[Any]:
        cur = self._conn.execute(sql, params)
        return cur.fetchall() if cur.description is not None else []

    def _run_many(self, sql: str, seq: list[tuple]) -> None:
        self._conn.executemany(sql, seq)

    def _begin(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _commit(self) -> None:
        self._conn.execute("COMMIT")

    def _rollback(self) -> None:
        self._conn.execute("ROLLBACK")

    def _apply_schema(self) -> None:
        self._conn.executescript(SCHEMA)

    def _migration_conn(self) -> Any:
        # Steps see a plain sqlite3 connection, as they always have.
        return self._conn


# ---------------------------------------------------------------- PostgreSQL

_PG_ROWID_TABLES = re.compile(r"CREATE TABLE IF NOT EXISTS (members|subjects|flags) \(")
_PG_REAL = re.compile(r"\bREAL\b")


def pg_sql(sql: str, with_params: bool = True) -> str:
    """Rewrite one SQLite flavoured statement for PostgreSQL.

    ? becomes %s, REAL becomes DOUBLE PRECISION, and the few tables that are listed in insertion
    order (members, subjects, flags) get a rowid column so ORDER BY ... rowid still works.
    """
    # A literal percent sign only needs doubling when psycopg will run placeholder substitution.
    out = sql.replace("%", "%%").replace("?", "%s") if with_params else sql
    if out.lstrip().upper().startswith(("CREATE", "ALTER")):
        out = _PG_REAL.sub("DOUBLE PRECISION", out)
        out = _PG_ROWID_TABLES.sub(
            lambda m: f"CREATE TABLE IF NOT EXISTS {m.group(1)} (rowid BIGINT GENERATED BY DEFAULT AS IDENTITY, ",
            out,
        )
    return out


# One lock number for every write transaction, so check-then-insert sections cannot interleave.
_PG_WRITE_LOCK_ID = 7_340_201


class _PgConn:
    """A psycopg connection with the small surface the migration steps and Database use."""

    dialect = "postgres"

    def __init__(self, url: str):
        import psycopg
        from psycopg.rows import dict_row

        self._psycopg = psycopg
        self._dict_row = dict_row
        self._url = url
        self.in_tx = False
        self._conn = None
        self._open()

    def _open(self) -> None:
        # prepare_threshold=None: no server side prepared statements, so a transaction pooler works too.
        self._conn = self._psycopg.connect(
            self._url, autocommit=True, row_factory=self._dict_row, prepare_threshold=None, connect_timeout=20
        )

    def close(self) -> None:
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass

    def _once(self, sql: str, params: tuple) -> list[Any]:
        cur = self._conn.execute(pg_sql(sql, bool(params)), params if params else None)
        return cur.fetchall() if cur.description is not None else []

    def execute(self, sql: str, params: Iterable[Any] = ()) -> QueryResult:
        params = tuple(params)
        try:
            return QueryResult(self._once(sql, params))
        except (self._psycopg.OperationalError, self._psycopg.InterfaceError) as exc:
            # A dropped connection (idle timeout, restart of the pooler). Safe to retry only
            # outside a transaction, because inside one the earlier statements are already gone.
            if self.in_tx or not (self._conn.closed or self._broken(exc)):
                raise
            log.warning("database connection lost, reconnecting")
            self.close()
            self._open()
            return QueryResult(self._once(sql, params))

    @staticmethod
    def _broken(exc: Exception) -> bool:
        text = str(exc).lower()
        return any(word in text for word in ("closed", "terminat", "server closed", "connection", "ssl", "eof"))

    def script(self, sql: str) -> None:
        for statement in [part.strip() for part in sql.split(";") if part.strip()]:
            self.execute(statement)


class PostgresDatabase(_BaseDatabase):
    dialect = "postgres"

    def __init__(self, url: str):
        super().__init__()
        self._pg = _PgConn(url)
        self.migrate()

    def close(self) -> None:
        with self.write_lock:
            self._pg.close()

    def _run(self, sql: str, params: tuple) -> list[Any]:
        return self._pg.execute(sql, params).fetchall()

    def _run_many(self, sql: str, seq: list[tuple]) -> None:
        for item in seq:
            self._pg.execute(sql, item)

    def _begin(self) -> None:
        self._pg.execute("BEGIN")
        self._pg.in_tx = True
        try:
            self._pg.execute("SELECT pg_advisory_xact_lock(?)", (_PG_WRITE_LOCK_ID,))
        except BaseException:
            self._pg.in_tx = False
            raise

    def _commit(self) -> None:
        try:
            self._pg.execute("COMMIT")
        finally:
            self._pg.in_tx = False

    def _rollback(self) -> None:
        try:
            self._pg.execute("ROLLBACK")
        finally:
            self._pg.in_tx = False

    def _apply_schema(self) -> None:
        self._pg.script(SCHEMA)

    def _migration_conn(self) -> Any:
        return self._pg


def open_database(settings: Any) -> _BaseDatabase:
    """Postgres when DATABASE_URL is set, otherwise the SQLite file under the data directory."""
    url = getattr(settings, "database_url", None)
    if url:
        return PostgresDatabase(url)
    return Database(settings.db_path)


class ImmediateTx:
    def __init__(self, db: _BaseDatabase):
        self.db = db

    def __enter__(self) -> _BaseDatabase:
        self.db.write_lock.acquire()
        try:
            self.db._begin()
        except BaseException:
            self.db.write_lock.release()
            raise
        return self.db

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.db._commit()
            else:
                self.db._rollback()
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
