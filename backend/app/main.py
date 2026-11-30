"""FastAPI application and v0.1 contract routes."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import asyncio
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import accounts, graphsense
from . import photos as photos_mod
from . import audio, exporter, retention, review, storage, store
from .audio import DecodeError
from .auth import AuthError, AuthUnavailable, SupabaseAuth
from .config import Settings, load_settings
from .db import Database, open_database
from .errors import (
    AppError,
    app_error_handler,
    http_exception_handler,
    storage_error_handler,
    unhandled_error_handler,
)
from .ids import new_id, utc_now
from .ratelimit import RateLimiter, client_ip
from .pipeline import JobRunner, Pipeline
from .provider import ProviderError, ProviderNotConfigured, provider_from_settings
from .vision import board_reader_from_settings
from .sniff import SniffError, sniff_audio, sniff_image
from .uploads import UploadSession, UploadStore
from .store import serialize_job, serialize_lecture, serialize_photo, serialize_recording

log = logging.getLogger("lectio")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INVITE_HEADER = "x-invite-token"
INVITE_NOT_VALID = "This invitation is not valid any more. Ask an editor or the owner of the class for a new link."
MEMBER_HEADER = "x-member-token"
JSON_BODY_MAX = 64 * 1024


class BodyLimitMiddleware:
    """Reject clearly oversized request bodies before handlers buffer them."""

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        length_header = headers.get("content-length")
        if length_header:
            try:
                length = int(length_header)
            except ValueError:
                length = 0
            if length > self.max_bytes:
                await self._reject(receive, send, already_consumed=False)
                return
        total = 0
        overflow = False

        async def limited_receive():
            nonlocal total, overflow
            message = await receive()
            if overflow:
                return message
            if message["type"] == "http.request":
                total += len(message.get("body") or b"")
                if total > self.max_bytes:
                    overflow = True
                    raise _BodyTooLarge()
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _BodyTooLarge:
            await self._reject(receive, send, already_consumed=True)

    async def _reject(self, receive, send, already_consumed: bool) -> None:
        if not already_consumed:
            more = True
            while more:
                message = await receive()
                if message["type"] == "http.disconnect":
                    break
                if message["type"] == "http.request":
                    more = bool(message.get("more_body"))
        body = json.dumps(
            {
                "error": {
                    "code": "file_too_large",
                    "message": "The request is larger than the upload limit.",
                    "retryable": False,
                }
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 400,
                "headers": [
                    [b"content-type", b"application/json"],
                    [b"content-length", str(len(body)).encode("ascii")],
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _BodyTooLarge(Exception):
    pass


def _clean_text(value: Any, field: str, *, max_len: int, required: bool = True) -> str:
    if value is None:
        if required:
            raise AppError(400, "invalid_request", f"{field} is required.")
        return ""
    if not isinstance(value, str):
        raise AppError(400, "invalid_request", f"{field} must be a string.")
    text = value.strip()
    if required and not text:
        raise AppError(400, "invalid_request", f"{field} is required.")
    if len(text) > max_len:
        raise AppError(400, "invalid_request", f"{field} is too long.")
    return text


_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _clean_optional(value: Any, field: str, *, max_len: int) -> str | None:
    text = _clean_text(value, field, max_len=max_len, required=False)
    return text or None


def _clean_units(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or not 0 <= value <= 30:
        raise AppError(400, "invalid_request", "units must be a whole number from 0 to 30.")
    return int(value)


def _clean_schedule(value: Any) -> list[dict]:
    """Weekly times for one course: [{day, start, end, venue}]. day is mon to sun, times are HH:MM."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise AppError(400, "invalid_request", "schedule must be a list.")
    if len(value) > store.MAX_SLOTS_PER_COURSE:
        raise AppError(400, "invalid_request", f"A course can have at most {store.MAX_SLOTS_PER_COURSE} weekly times.")
    out, seen = [], set()
    for item in value:
        if not isinstance(item, dict):
            raise AppError(400, "invalid_request", "Each weekly time must be an object.")
        day = _clean_text(item.get("day"), "day", max_len=12).lower()[:3]
        if day not in store.DAYS:
            raise AppError(400, "invalid_request", "day must be one of mon, tue, wed, thu, fri, sat, sun.")
        start = _clean_text(item.get("start"), "start", max_len=5)
        end = _clean_text(item.get("end"), "end", max_len=5)
        if not _TIME_RE.match(start) or not _TIME_RE.match(end):
            raise AppError(400, "invalid_request", "start and end must be times like 09:00.")
        if end <= start:
            raise AppError(400, "invalid_request", "A class must end after it starts.")
        venue = _clean_optional(item.get("venue"), "venue", max_len=120)
        key = (day, start, end)
        if key in seen:
            raise AppError(400, "invalid_request", "The same weekly time is listed twice.")
        seen.add(key)
        out.append({"day": day, "start": start, "end": end, "venue": venue})
    return out


def _safe_filename(name: str | None, fallback: str) -> str:
    raw = (name or "").replace("\\", "/").replace("\x00", "")
    base = Path(raw).name.strip()
    if not base or base in {".", ".."}:
        return fallback
    return base[:200]


def _clean_time(value, field: str) -> str | None:
    """An optional ISO 8601 moment, returned as UTC with a trailing Z."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    parsed = photos_mod.parse_iso(value) if isinstance(value, str) else None
    if parsed is None:
        raise AppError(400, "invalid_request", f"{field} must be an ISO 8601 date and time.")
    return parsed.isoformat().replace("+00:00", "Z")


def _finite_float(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AppError(400, "invalid_request", f"{field} must be a number.") from exc
    if not math.isfinite(number):
        raise AppError(400, "invalid_request", f"{field} must be a finite number.")
    return number


def _require_token(request: Request) -> str:
    token = request.headers.get(INVITE_HEADER) or request.headers.get("X-Invite-Token")
    if not token or not token.strip():
        raise AppError(401, "unauthorized", "Missing invite token.")
    return token.strip()


def _class_from_token(db: Database, token: str) -> dict:
    cls = store.class_by_token(db, token)
    if cls is None:
        raise AppError(401, "unauthorized", INVITE_NOT_VALID)
    return cls


def _signin_view(settings: Settings, db: Database, member: dict) -> tuple[str, dict | None]:
    """The role a member can use right now, and what they still have to do about signing in.

    Owners and editors (and the planned lecturer, admin and premium roles) are tied to an account.
    Someone who had the role before sign-in existed is not locked out: with role_signin=grace they
    keep it for role_grace_days from the first time they are seen, then act as a member until they
    sign in (nothing they can read goes away). With role_signin=on that happens at once, and with
    off nothing changes. Without the Google sign-in configured nothing is enforced at all.
    """
    role = member["role"]
    mode = settings.role_signin
    if mode == "off" or not settings.auth_enabled or member.get("account_id") or not accounts.role_needs_account(role):
        return role, None
    due = member.get("signin_due_at")
    if due is None and mode == "grace":
        due = accounts.due_in(settings.role_grace_days)
        with db.immediate():
            accounts.set_signin_due(db, member["class_id"], member["display_name"], due)
    overdue = mode == "on" or (due is not None and due <= utc_now())
    return ("member" if overdue else role), {
        "required": True, "overdue": overdue, "dueAt": due, "keepsRole": role,
    }


def _actor(request: Request) -> dict:
    """Who is calling. A personal member token gives a named member with a stored role.

    A request with only the class invitation is treated as an unnamed caller whose role comes from
    the LECTIO_LEGACY_INVITE_ROLE setting (member by default). With sign-in enforced, an unnamed caller
    can never act above member, because there is no one to tie the role to.
    """
    cached = getattr(request.state, "actor", None)
    if cached is not None:
        return cached
    db = request.app.state.db
    settings: Settings = request.app.state.settings
    member_token = (request.headers.get(MEMBER_HEADER) or "").strip()
    if member_token:
        member = store.member_by_token(db, member_token)
        if member is None:
            raise AppError(401, "unauthorized", "Invalid member token.")
        cls = store.class_by_id(db, member["class_id"])
        if cls is None:
            raise AppError(401, "unauthorized", "Invalid member token.")
        role, signin = _signin_view(settings, db, member)
        actor = {
            "class": cls, "role": role, "name": member["display_name"], "via": "member",
            "member": member, "signin": signin,
        }
    else:
        token = _require_token(request)
        cls = _class_from_token(db, token)
        role = settings.legacy_invite_role
        if settings.role_signin != "off" and settings.auth_enabled and accounts.role_needs_account(role):
            role = "member"
        actor = {"class": cls, "role": role, "name": None, "via": "invite", "member": None, "signin": None}
    request.state.actor = actor
    return actor


def _require_role(request: Request, minimum: str, action: str) -> dict:
    actor = _actor(request)
    if store.ROLE_RANK[actor["role"]] < store.ROLE_RANK[minimum]:
        who = "an editor or the owner" if minimum == "editor" else "the owner"
        raise AppError(
            403,
            "forbidden",
            f"Only {who} of this class can {action}.",
            details={"requiredRole": minimum, "yourRole": actor["role"]},
        )
    return actor


def _viewer(request: Request) -> dict:
    actor = _actor(request)
    return {"role": actor["role"], "displayName": actor["name"]}


def _require_class(request: Request, class_id: str) -> dict:
    cls = _actor(request)["class"]
    if cls["id"] != class_id:
        raise AppError(404, "not_found", "Class not found.")
    return cls


def _require_lecture(request: Request, lecture_id: str) -> tuple[dict, dict]:
    cls = _actor(request)["class"]
    lecture = store.lecture_by_id(request.app.state.db, lecture_id)
    if lecture is None or lecture["class_id"] != cls["id"]:
        raise AppError(404, "not_found", "Lecture not found.")
    return cls, lecture


def _lecture_processing(db: Database, lecture: dict) -> bool:
    job = None
    if lecture.get("current_job_id"):
        job = store.job_by_id(db, lecture["current_job_id"])
    return store.job_is_active(job)


def _export_available(settings: Settings, lecture: dict) -> bool:
    return lecture.get("revision", 0) >= 1 and exporter.reader_is_configured(settings.offline_reader_dir)


def _lecture_payload(request: Request, lecture: dict, course_code: str) -> dict:
    settings: Settings = request.app.state.settings
    db = request.app.state.db
    subject = store.subject_by_id(db, lecture["subject_id"]) if lecture.get("subject_id") else None
    return serialize_lecture(
        db,
        lecture,
        export_available=_export_available(settings, lecture),
        course_code=course_code,
        subject=subject,
        viewer=_viewer(request),
        include_review=store.ROLE_RANK[_actor(request)["role"]] >= store.ROLE_RANK["editor"],
        flags=store.flag_summary(
            db,
            lecture["id"],
            editor=store.ROLE_RANK[_actor(request)["role"]] >= store.ROLE_RANK["editor"],
            member_name=_actor(request)["name"],
        ),
    )


def _mb(num_bytes: int) -> str:
    value = num_bytes / (1024 * 1024)
    return f"{value:.0f}" if value >= 10 or value == int(value) else f"{value:.1f}"


HEAD_BYTES = 16 * 1024


async def _stream_to_temp(
    request: Request, upload: UploadFile, max_bytes: int, tmp_dir: Path
) -> tuple[Path, int, bytes]:
    """Copy an uploaded file to disk in pieces. Memory use stays small for any size.

    Returns (temp path, byte count, first HEAD_BYTES for type sniffing).
    """
    too_large = AppError(
        400, "file_too_large", f"The file is larger than the {_mb(max_bytes)} MB limit."
    )
    header = request.headers.get("content-length")
    if header:
        try:
            length = int(header)
        except ValueError:
            length = None
        else:
            # Multipart includes extra wrapper bytes; still reject clearly oversized requests.
            if length > max_bytes + (1024 * 1024):
                raise too_large
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{new_id('tmp')}.part"
    total = 0
    head = b""
    try:
        with tmp.open("wb") as out:
            while True:
                piece = await upload.read(256 * 1024)
                if not piece:
                    break
                total += len(piece)
                if total > max_bytes:
                    raise too_large
                if len(head) < HEAD_BYTES:
                    head += piece[: HEAD_BYTES - len(head)]
                out.write(piece)
        if total == 0:
            raise AppError(400, "invalid_request", "A file is required.")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp, total, head


async def _optional_json(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    if len(raw) > JSON_BODY_MAX:
        raise AppError(400, "invalid_request", "Request body is too large.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(400, "invalid_request", "Request body must be JSON.") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise AppError(400, "invalid_request", "Request body must be a JSON object.")
    return data


def create_app(
    settings: Settings | None = None,
    provider=None,
    worker_mode: str = "thread",
    media_store=None,
    board_reader=None,
) -> FastAPI:
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = settings.data_dir / "tmp"
    shutil.rmtree(tmp_dir, ignore_errors=True)  # leftovers from an interrupted request
    media = media_store if media_store is not None else storage.build_media_store(settings)
    try:
        media.ensure_ready()
    except storage.StorageError as exc:
        log.error("media store is not ready: %s", exc)
    db = open_database(settings)
    ai = provider if provider is not None else provider_from_settings(settings)
    reader = board_reader if board_reader is not None else board_reader_from_settings(settings)
    board_reading_on = board_reader is not None or settings.board_reader_configured
    pipeline = Pipeline(db, media, ai)
    runner = JobRunner(pipeline, mode=worker_mode)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        runner.start()
        try:
            await run_in_threadpool(retention.sweep_all, db, media, settings)
        except Exception:
            logging.getLogger("lectio").warning("recording sweep at start failed", exc_info=True)
        yield
        runner.stop()
        db.close()

    app = FastAPI(title="Lectio", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.media = media
    app.state.provider = ai
    app.state.board_reader = reader
    app.state.runner = runner
    app.state.pipeline = pipeline
    limiter = RateLimiter()
    app.state.limiter = limiter
    auth_client = (
        SupabaseAuth(settings.supabase_url, settings.supabase_service_key) if settings.auth_enabled else None
    )
    app.state.auth = auth_client

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["X-Invite-Token", "X-Member-Token", "Authorization", "Content-Type", "Accept"],
        max_age=600,
    )
    # Multipart wrapper bytes are allowed a 1 MB margin on top of the file cap.
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_upload_bytes + (1024 * 1024))
    uploads = UploadStore(settings.data_dir / "uploads", settings.upload_session_ttl_sec)
    uploads.purge_expired()
    app.state.uploads = uploads
    upload_locks: dict[str, asyncio.Lock] = {}
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(storage.StorageError, storage_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    @app.get("/health")
    def health():
        return {"ok": True}

    def _first_course_code(cls: dict) -> str | None:
        first = store.default_subject(db, cls["id"])
        return first["code"] if first else (cls.get("course_code") or None)

    def _course_views(class_id: str, counts: dict | None = None) -> list[dict]:
        slots = store.slots_for_class(db, class_id)
        return [
            store.serialize_subject(row, (counts or {}).get(row["id"], 0), slots.get(row["id"], []))
            for row in store.subjects_for_class(db, class_id)
        ]

    def _class_payload(cls: dict, *, include_invite: bool) -> dict:
        return {
            "id": cls["id"],
            "name": cls["title"],
            "level": cls.get("level"),
            "department": cls.get("department"),
            "session": cls.get("session"),
            # Older clients read title and courseCode. title is the class name; courseCode is the first course.
            "title": cls["title"],
            "courseCode": _first_course_code(cls),
            "inviteToken": cls["invite_token"] if include_invite and cls.get("invite_active", 1) else None,
            "inviteActive": bool(cls.get("invite_active", 1)) if include_invite else None,
            "inviteChangedAt": cls.get("invite_changed_at") if include_invite else None,
            "inviteChangedBy": cls.get("invite_changed_by") if include_invite else None,
            "createdAt": cls.get("created_at"),
        }

    def _can_see_invite(actor: dict) -> bool:
        return store.ROLE_RANK[actor["role"]] >= store.ROLE_RANK["editor"]

    def _course_fields(body: dict, *, partial: bool = False) -> dict:
        """Column values from a course body. With partial=True only the keys that were sent are returned."""
        fields: dict = {}
        if not partial or "code" in body:
            fields["code"] = _clean_text(body.get("code"), "code", max_len=40)
        if not partial or "title" in body:
            fields["title"] = _clean_text(body.get("title"), "title", max_len=200)
        if not partial or "units" in body:
            fields["units"] = _clean_units(body.get("units"))
        if not partial or "lecturer" in body:
            fields["lecturer"] = _clean_optional(body.get("lecturer"), "lecturer", max_len=120)
        return fields

    def _same_code_taken(class_id: str, code: str, except_id: str | None = None) -> bool:
        return any(
            row["code"].strip().lower() == code.lower() and row["id"] != except_id
            for row in store.subjects_for_class(db, class_id)
        )

    @app.post("/v1/classes", status_code=201)
    async def create_class(request: Request):
        """A class is a student group with a name. Courses are added to it (here or later).

        Older clients that send courseCode and title still work: the class is named after the
        title and that one course is created.
        """
        body = await _optional_json(request)
        created_by = _clean_text(body.get("createdByDisplayName"), "createdByDisplayName", max_len=80)
        # With role_signin=on, the owner role needs a sign-in from the first moment. In grace mode a
        # sign-in is optional here and the new owner has role_grace_days to add one.
        needs_signin = auth_client is not None and settings.role_signin == "on"
        has_bearer = request.headers.get("authorization", "").lower().startswith("bearer ")
        identity = None
        device_key = device_label = None
        if has_bearer or needs_signin:
            _limit(request, "account", client_ip(request, settings.proxy_hops), settings.account_rate_ip)
            identity = await run_in_threadpool(_verified_identity, request)
            device_key, device_label = _device_fields(body)
        legacy_code = None
        if body.get("name") is None and body.get("courseCode") is not None:
            legacy_code = _clean_text(body.get("courseCode"), "courseCode", max_len=80)
            name = _clean_text(body.get("title"), "title", max_len=200)
        else:
            name = _clean_text(body.get("name"), "name", max_len=120)
        level = _clean_optional(body.get("level"), "level", max_len=40)
        department = _clean_optional(body.get("department"), "department", max_len=120)
        session = _clean_optional(body.get("session"), "session", max_len=40)
        courses_in = body.get("courses")
        if courses_in is None:
            courses_in = []
        if not isinstance(courses_in, list) or len(courses_in) > store.MAX_COURSES_PER_CLASS:
            raise AppError(400, "invalid_request", f"courses must be a list of at most {store.MAX_COURSES_PER_CLASS}.")
        prepared = []
        for item in courses_in:
            if not isinstance(item, dict):
                raise AppError(400, "invalid_request", "Each course must be an object.")
            prepared.append((_course_fields(item), _clean_schedule(item.get("schedule"))))
        codes = [fields["code"].lower() for fields, _ in prepared]
        if len(set(codes)) != len(codes):
            raise AppError(400, "invalid_request", "Two courses have the same code.")
        with db.immediate():
            cls = store.create_class(
                db, name, created_by, level=level, department=department, session=session,
                legacy_course_code=legacy_code,
            )
            if identity is not None:
                account = accounts.upsert_account(db, identity["sub"], identity["email"], identity["name"])
                try:
                    device = accounts.register_device(db, account["id"], device_key, device_label, settings.max_devices)
                except accounts.DeviceLimit as exc:
                    raise _device_limit_error(exc, device_key) from exc
                owner_row = store.member_by_name(db, cls["id"], created_by)
                accounts.link_member(db, owner_row, account, device)
            elif auth_client is not None and settings.role_signin == "grace":
                accounts.set_signin_due(db, cls["id"], created_by, accounts.due_in(settings.role_grace_days))
            for fields, slots in prepared:
                course = store.create_subject(
                    db, cls["id"], fields["code"], fields["title"], created_by, fields["units"], fields["lecturer"]
                )
                store.replace_slots(db, course["id"], cls["id"], slots)
        courses = _course_views(cls["id"])
        return {
            "class": _class_payload(cls, include_invite=True),
            "member": {"displayName": created_by, "role": "owner", "memberToken": cls["owner_token"]},
            "courses": courses,
            "subject": courses[0] if courses else None,
        }

    @app.patch("/v1/classes/{class_id}")
    async def update_class(request: Request, class_id: str):
        cls = _require_class(request, class_id)
        _require_role(request, "editor", "change the class details")
        body = await _optional_json(request)
        fields: dict = {}
        if "name" in body:
            fields["title"] = _clean_text(body.get("name"), "name", max_len=120)
        for key, limit in (("level", 40), ("department", 120), ("session", 40)):
            if key in body:
                fields[key] = _clean_optional(body.get(key), key, max_len=limit)
        if not fields:
            raise AppError(400, "invalid_request", "Send name, level, department or session.")
        with db.immediate():
            cls = store.update_class(db, cls["id"], fields)
        return {"class": _class_payload(cls, include_invite=True)}

    @app.post("/v1/classes/join")
    async def join_class(request: Request):
        _limit(request, "join-ip", client_ip(request, settings.proxy_hops), settings.join_rate_ip)
        body = await _optional_json(request)
        token = _clean_text(body.get("inviteToken"), "inviteToken", max_len=200)
        name = _clean_text(body.get("displayName"), "displayName", max_len=80)
        # A link only ever makes a plain member. Any role, account or privilege in the request is ignored.
        _limit(request, "join-class", hashlib.sha256(token.encode()).hexdigest()[:24], settings.join_rate_class)
        with db.immediate():
            cls = store.class_by_token(db, token)
            if cls is None:
                raise AppError(401, "unauthorized", INVITE_NOT_VALID)
            outcome, member, member_token = store.join_member(db, cls["id"], name)
            if outcome == "taken":
                raise AppError(
                    409,
                    "name_taken",
                    "That name is already used in this class on another device. Choose a different name, "
                    "or ask the class owner for help.",
                    details={"canSignIn": _can_sign_in()},
                )
        return {
            "class": {
                "id": cls["id"], "name": cls["title"], "level": cls.get("level"),
                "department": cls.get("department"), "session": cls.get("session"),
                "title": cls["title"], "courseCode": _first_course_code(cls),
            },
            "member": {
                "displayName": name,
                "role": member["role"],
                "memberToken": member_token,
                "claimedExistingName": outcome == "claimed",
            },
        }

    # ---- accounts: optional sign-in, device cap, abuse limits

    def _limit(request: Request, bucket: str, key: str, limit: int) -> None:
        wait = limiter.hit(f"{bucket}:{key}", limit, settings.rate_window_sec)
        if wait is not None:
            raise AppError(
                429, "rate_limited", "Too many attempts. Wait a few minutes and try again.",
                retryable=True, headers={"Retry-After": str(wait)},
            )

    def _verified_identity(request: Request) -> dict:
        if auth_client is None:
            raise AppError(404, "auth_disabled", "Sign-in is not switched on for this service.")
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer ") or not header[7:].strip():
            raise AppError(401, "sign_in_required", "Sign in to continue.")
        try:
            return auth_client.verify(header[7:])
        except AuthError as exc:
            raise AppError(401, "sign_in_invalid", str(exc)) from exc
        except AuthUnavailable as exc:
            raise AppError(503, "auth_unavailable", "Sign-in could not be checked. Try again shortly.", retryable=True) from exc

    def _device_fields(body: dict) -> tuple[str, str | None]:
        key = _clean_text(body.get("deviceKey"), "deviceKey", max_len=80)
        if len(key) < 16:
            raise AppError(400, "invalid_request", "deviceKey must be at least 16 characters.")
        label = _clean_optional(body.get("deviceLabel"), "deviceLabel", max_len=80)
        return key, label

    def _device_limit_error(exc: accounts.DeviceLimit, current_key: str | None = None) -> AppError:
        return AppError(
            409, "device_limit",
            f"This account is already used on {exc.limit} devices. Remove one to add this device.",
            details={"limit": exc.limit, "devices": [accounts.serialize_device(d, current_key) for d in exc.devices]},
        )

    def _can_sign_in() -> bool:
        return auth_client is not None

    def _me_payload(actor: dict) -> dict:
        member = actor.get("member")
        out = {"role": actor["role"], "displayName": actor["name"]}
        if member is None:
            return out
        linked = bool(member.get("account_id"))
        out["linked"] = linked
        out["signIn"] = actor.get("signin")
        out["progressCount"] = accounts.progress_count(db, member["class_id"], member["display_name"])
        if linked:
            account = accounts.account_by_id(db, member["account_id"])
            out["email"] = account["email"] if account else None
        return out

    @app.get("/v1/auth/config")
    def auth_config():
        """What the web page needs to offer sign-in. Nothing secret."""
        return {
            "enabled": _can_sign_in(),
            "provider": "google" if _can_sign_in() else None,
            "supabaseUrl": settings.supabase_url if _can_sign_in() else None,
            "roleSignIn": settings.role_signin if _can_sign_in() else "off",
            "graceDays": settings.role_grace_days,
            "maxDevices": settings.max_devices,
            "phone": "planned",
        }

    @app.post("/v1/account/restore")
    async def account_restore(request: Request):
        """Sign in on a device. Returns every membership of the account with a token for this device.

        When the device already holds a member of its own (it joined by a link first), send that
        member's token too: it is merged into the account's membership of the same class, so there
        are no duplicates. Joining never needed a sign-in; this only brings back what was saved.
        """
        _limit(request, "account", client_ip(request, settings.proxy_hops), settings.account_rate_ip)
        body = await _optional_json(request)
        device_key, device_label = _device_fields(body)
        identity = await run_in_threadpool(_verified_identity, request)
        local_token = (request.headers.get(MEMBER_HEADER) or "").strip()
        with db.immediate():
            account = accounts.upsert_account(db, identity["sub"], identity["email"], identity["name"])
            try:
                device = accounts.register_device(db, account["id"], device_key, device_label, settings.max_devices)
            except accounts.DeviceLimit as exc:
                raise _device_limit_error(exc, device_key) from exc
            linked_here = None
            if local_token:
                held = store.member_by_token(db, local_token)
                if held is None:
                    raise AppError(401, "unauthorized", "Invalid member token.")
                raw = db.execute("SELECT * FROM members WHERE member_token = ?", (local_token,)).fetchone()
                if raw is not None:
                    linked_here = accounts.link_member(db, dict(raw), account, device)
            result = []
            for item in accounts.memberships(db, account["id"]):
                token = accounts.device_token_for(db, device["id"], item["class_id"], item["display_name"])
                result.append({
                    "class": {
                        "id": item["class_id"], "name": item["class_name"], "level": item["level"],
                        "department": item["department"], "session": item["session"],
                    },
                    "member": {"displayName": item["display_name"], "role": item["role"], "memberToken": token},
                })
        return {
            "account": {"email": account["email"], "name": account["name"]},
            "device": accounts.serialize_device(device, device_key),
            "memberships": result,
            "linkedClassId": linked_here["class_id"] if linked_here else None,
        }

    @app.post("/v1/account/link")
    async def account_link(request: Request):
        """Tie this device's member to the signed-in account (merging if the account has one in the class)."""
        if not (request.headers.get(MEMBER_HEADER) or "").strip():
            raise AppError(401, "unauthorized", "Missing member token.")
        return await account_restore(request)

    @app.get("/v1/me")
    def get_me(request: Request):
        actor = _actor(request)
        if actor["via"] != "member":
            raise AppError(403, "member_required", "Join the class to have a personal place in it.")
        return {"me": _me_payload(actor), "classId": actor["class"]["id"], "canSignIn": _can_sign_in()}

    @app.post("/v1/account/devices/list")
    async def account_devices(request: Request):
        """The devices of the signed-in account (needs a fresh sign-in, so a lost phone cannot list them)."""
        _limit(request, "account", client_ip(request, settings.proxy_hops), settings.account_rate_ip)
        body = await _optional_json(request)
        current = body.get("deviceKey") if isinstance(body.get("deviceKey"), str) else None
        identity = await run_in_threadpool(_verified_identity, request)
        account = accounts.upsert_account(db, identity["sub"], identity["email"], identity["name"])
        return {
            "limit": settings.max_devices,
            "devices": [accounts.serialize_device(d, current) for d in accounts.devices_for_account(db, account["id"])],
        }

    @app.delete("/v1/account/devices/{device_id}", status_code=204)
    async def account_revoke_device(request: Request, device_id: str):
        """Cut a device off (a lost phone). Needs a fresh sign-in."""
        _limit(request, "account", client_ip(request, settings.proxy_hops), settings.account_rate_ip)
        identity = await run_in_threadpool(_verified_identity, request)
        with db.immediate():
            account = accounts.upsert_account(db, identity["sub"], identity["email"], identity["name"])
            if not accounts.revoke_device(db, account["id"], device_id):
                raise AppError(404, "not_found", "Device not found.")
        return Response(status_code=204)

    def _own_member(request: Request) -> dict:
        actor = _actor(request)
        if actor["via"] != "member":
            raise AppError(403, "member_required", "Join the class to save progress.")
        return actor["member"]

    def _progress_ids(kind: str, key: str) -> None:
        if kind not in accounts.PROGRESS_KINDS:
            raise AppError(400, "invalid_request", f"kind must be one of: {', '.join(accounts.PROGRESS_KINDS)}.")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", key):
            raise AppError(400, "invalid_request", "key must be 1 to 80 letters, digits or _ . : -")

    @app.get("/v1/me/progress")
    def list_progress(request: Request):
        member = _own_member(request)
        return {"progress": accounts.progress_list(db, member["class_id"], member["display_name"])}

    @app.put("/v1/me/progress/{kind}/{key}")
    async def put_progress(request: Request, kind: str, key: str):
        member = _own_member(request)
        _progress_ids(kind, key)
        body = await _optional_json(request)
        if "value" not in body:
            raise AppError(400, "invalid_request", "Send a value.")
        with db.immediate():
            entry = accounts.progress_put(db, member["class_id"], member["display_name"], kind, key, body["value"])
        return {"entry": entry}

    @app.delete("/v1/me/progress/{kind}/{key}", status_code=204)
    def delete_progress(request: Request, kind: str, key: str):
        member = _own_member(request)
        _progress_ids(kind, key)
        with db.immediate():
            accounts.progress_delete(db, member["class_id"], member["display_name"], kind, key)
        return Response(status_code=204)


    @app.get("/v1/classes/{class_id}")
    def get_class(request: Request, class_id: str):
        cls = _require_class(request, class_id)
        actor = _actor(request)
        raw_lectures = store.lectures_for_class(db, cls["id"])
        default = store.default_subject(db, cls["id"])
        lectures = [
            {
                "id": item["id"],
                "title": item["title"],
                "lectureDate": item["lecture_date"],
                "status": item["status"],
                "revision": item["revision"],
                "updatedAt": item["updated_at"],
                "courseId": item.get("subject_id") or (default["id"] if default else None),
                "subjectId": item.get("subject_id") or (default["id"] if default else None),
            }
            for item in raw_lectures
        ]
        counts: dict[str, int] = {}
        for item in lectures:
            counts[item["subjectId"]] = counts.get(item["subjectId"], 0) + 1
        courses = _course_views(cls["id"], counts)
        return {
            "class": _class_payload(cls, include_invite=_can_see_invite(actor)),
            "me": _me_payload(actor),
            "courses": courses,
            "subjects": courses,
            "lectures": lectures,
        }

    @app.post("/v1/classes/{class_id}/invite/rotate")
    def rotate_invite(request: Request, class_id: str):
        _require_class(request, class_id)
        actor = _require_role(request, "editor", "replace the invitation")
        with db.immediate():
            cls = store.rotate_invite(db, class_id, actor["name"] or "Class editor")
        return {"class": _class_payload(cls, include_invite=True)}

    @app.delete("/v1/classes/{class_id}/invite")
    def cancel_invite(request: Request, class_id: str):
        _require_class(request, class_id)
        actor = _require_role(request, "editor", "cancel the invitation")
        with db.immediate():
            cls = store.cancel_invite(db, class_id, actor["name"] or "Class editor")
        return {"class": _class_payload(cls, include_invite=True)}

    @app.delete("/v1/classes/{class_id}", status_code=204)
    def delete_class(request: Request, class_id: str):
        _require_class(request, class_id)
        _require_role(request, "owner", "delete the class")
        with db.immediate():
            store.delete_class(db, media, class_id)
        return Response(status_code=204)

    @app.get("/v1/classes/{class_id}/members")
    def list_members(request: Request, class_id: str):
        _require_class(request, class_id)
        _require_role(request, "editor", "see the member list")
        return {"members": [store.serialize_member(m) for m in store.members_for_class(db, class_id)]}

    @app.put("/v1/classes/{class_id}/members")
    async def set_role(request: Request, class_id: str):
        _require_class(request, class_id)
        _require_role(request, "owner", "change roles")
        body = await _optional_json(request)
        name = _clean_text(body.get("displayName"), "displayName", max_len=80)
        role = _clean_text(body.get("role"), "role", max_len=20)
        if role not in {"member", "editor"}:
            raise AppError(400, "invalid_request", "role must be member or editor.")
        with db.immediate():
            target = store.member_by_name(db, class_id, name)
            if target is None:
                raise AppError(404, "not_found", "Member not found.")
            if target.get("merged_into"):
                target = store.member_by_name(db, class_id, target["merged_into"])
                name = target["display_name"]
            if target["role"] == "owner":
                raise AppError(400, "invalid_request", "The owner role cannot be changed.")
            if (
                accounts.role_needs_account(role) and not target.get("account_id")
                and settings.auth_enabled and settings.role_signin != "off"
            ):
                if settings.role_signin == "on":
                    raise AppError(
                        409, "account_required",
                        f"{name} has to sign in before they can be an {role}. Ask them to tap Save your progress and sign in.",
                        details={"requiredFor": role},
                    )
            store.set_member_role(db, class_id, name, role)
            if (
                accounts.role_needs_account(role) and not target.get("account_id")
                and settings.auth_enabled and settings.role_signin == "grace"
            ):
                accounts.set_signin_due(db, class_id, name, accounts.due_in(settings.role_grace_days))
            elif role == "member":
                accounts.set_signin_due(db, class_id, name, None)
            target = store.member_by_name(db, class_id, name)
        return {"member": store.serialize_member(target)}

    def _require_course_role(request: Request, action: str) -> dict:
        return _require_role(request, request.app.state.settings.course_role, action)

    @app.get("/v1/classes/{class_id}/courses")
    def list_courses(request: Request, class_id: str):
        cls = _require_class(request, class_id)
        counts: dict[str, int] = {}
        for item in store.lectures_for_class(db, cls["id"]):
            if item.get("subject_id"):
                counts[item["subject_id"]] = counts.get(item["subject_id"], 0) + 1
        return {"courses": _course_views(cls["id"], counts)}

    async def _add_course(request: Request, class_id: str) -> dict:
        cls = _require_class(request, class_id)
        actor = _require_course_role(request, "add a course")
        body = await _optional_json(request)
        fields = _course_fields(body)
        slots = _clean_schedule(body.get("schedule"))
        with db.immediate():
            if len(store.subjects_for_class(db, cls["id"])) >= store.MAX_COURSES_PER_CLASS:
                raise AppError(400, "course_limit", f"A class can have at most {store.MAX_COURSES_PER_CLASS} courses.")
            if _same_code_taken(cls["id"], fields["code"]):
                raise AppError(409, "course_exists", "This class already has a course with that code.")
            course = store.create_subject(
                db, cls["id"], fields["code"], fields["title"], actor["name"], fields["units"], fields["lecturer"]
            )
            store.replace_slots(db, course["id"], cls["id"], slots)
        return store.serialize_subject(course, 0, store.slots_for_subject(db, course["id"]))

    @app.post("/v1/classes/{class_id}/courses", status_code=201)
    async def create_course(request: Request, class_id: str):
        return {"course": await _add_course(request, class_id)}

    @app.post("/v1/classes/{class_id}/subjects", status_code=201)
    async def create_subject(request: Request, class_id: str):
        """The older name for a course."""
        course = await _add_course(request, class_id)
        return {"subject": course, "course": course}

    def _require_course(request: Request, course_id: str) -> tuple[dict, dict]:
        cls = _actor(request)["class"]
        course = store.subject_by_id(db, course_id)
        if course is None or course["class_id"] != cls["id"]:
            raise AppError(404, "not_found", "Course not found.")
        return cls, course

    @app.patch("/v1/courses/{course_id}")
    async def update_course(request: Request, course_id: str):
        cls, course = _require_course(request, course_id)
        _require_course_role(request, "change a course")
        body = await _optional_json(request)
        fields = _course_fields(body, partial=True)
        has_schedule = "schedule" in body
        if not fields and not has_schedule:
            raise AppError(400, "invalid_request", "Send code, title, units, lecturer or schedule.")
        slots = _clean_schedule(body.get("schedule")) if has_schedule else None
        with db.immediate():
            if store.subject_by_id(db, course_id) is None:
                raise AppError(404, "not_found", "Course not found.")
            if "code" in fields and _same_code_taken(cls["id"], fields["code"], except_id=course_id):
                raise AppError(409, "course_exists", "This class already has a course with that code.")
            course = store.update_subject(db, course_id, fields)
            if slots is not None:
                store.replace_slots(db, course_id, cls["id"], slots)
        return {"course": store.serialize_subject(
            course, store.lesson_count_for_subject(db, course_id), store.slots_for_subject(db, course_id))}

    @app.put("/v1/courses/{course_id}/schedule")
    async def set_course_schedule(request: Request, course_id: str):
        cls, course = _require_course(request, course_id)
        _require_course_role(request, "change a course")
        body = await _optional_json(request)
        slots = _clean_schedule(body.get("schedule") if "schedule" in body else body.get("slots"))
        with db.immediate():
            if store.subject_by_id(db, course_id) is None:
                raise AppError(404, "not_found", "Course not found.")
            store.replace_slots(db, course_id, cls["id"], slots)
        return {"course": store.serialize_subject(
            course, store.lesson_count_for_subject(db, course_id), store.slots_for_subject(db, course_id))}

    @app.delete("/v1/courses/{course_id}", status_code=204)
    def delete_course(request: Request, course_id: str):
        _require_course(request, course_id)
        _require_course_role(request, "remove a course")
        with db.immediate():
            if store.lesson_count_for_subject(db, course_id):
                raise AppError(
                    409, "course_has_lessons",
                    "This course still has lessons. Remove its lessons first, then remove the course.",
                )
            store.delete_subject(db, course_id)
        return Response(status_code=204)

    @app.post("/v1/classes/{class_id}/lectures", status_code=201)
    async def create_lecture(request: Request, class_id: str):
        cls = _require_class(request, class_id)
        body = await _optional_json(request)
        title = _clean_text(body.get("title"), "title", max_len=200)
        lecture_date = _clean_text(body.get("lectureDate"), "lectureDate", max_len=32)
        if not DATE_RE.match(lecture_date):
            raise AppError(400, "invalid_request", "lectureDate must be YYYY-MM-DD.")
        subject_id = body.get("courseId") if body.get("courseId") is not None else body.get("subjectId")
        if subject_id is None and store.default_subject(db, cls["id"]) is None:
            raise AppError(400, "course_required", "Add a course to this class first, then add lessons to it.")
        if subject_id is not None:
            subject_id = _clean_text(subject_id, "courseId", max_len=80)
            subject = store.subject_by_id(db, subject_id)
            if subject is None or subject["class_id"] != cls["id"]:
                raise AppError(404, "not_found", "Course not found.")
        with db.immediate():
            lecture = store.create_lecture(db, cls["id"], title, lecture_date, subject_id)
        # Reload after commit
        lecture = store.lecture_by_id(db, lecture["id"])
        return {"lecture": _lecture_payload(request, lecture, cls["course_code"])}

    @app.get("/v1/lectures/{lecture_id}")
    def get_lecture(request: Request, lecture_id: str):
        cls, lecture = _require_lecture(request, lecture_id)
        _sweep(lecture_id)
        return {"lecture": _lecture_payload(request, lecture, cls["course_code"])}

    @app.delete("/v1/lectures/{lecture_id}", status_code=204)
    def delete_lecture(request: Request, lecture_id: str):
        _require_lecture(request, lecture_id)
        _require_role(request, "editor", "delete a lesson")
        with db.immediate():
            store.delete_lecture(db, media, lecture_id)
        return Response(status_code=204)

    def _register_recording(
        cls: dict, lecture_id: str, tmp: Path, head: bytes, size: int, uploaded_by: str, file_name: str,
        started_at: str | None = None,
    ) -> dict:
        """Validate a fully received audio file and attach it to the lecture.

        Blocking (ffprobe and ffmpeg run here), so callers use run_in_threadpool.
        The temp file is always consumed: moved into media on success, deleted on any failure.
        """
        rel: str | None = None
        stored = False
        try:
            try:
                mime = sniff_audio(head)
            except SniffError as exc:
                raise AppError(400, "unsupported_type", exc.message) from exc
            asset_id = new_id("ast")
            rel = storage.asset_rel_path(cls["id"], asset_id, mime)
            try:
                duration = audio.probe_duration_sec(tmp)
                # Confirm ffmpeg can actually decode samples, not just read a header.
                audio.verify_decodable(tmp, duration)
            except DecodeError as exc:
                raise AppError(400, "unsupported_type", exc.message) from exc
            if (
                settings.max_duration_sec > 0
                and duration > settings.max_duration_sec + settings.duration_tolerance_sec
            ):
                raise AppError(
                    400,
                    "duration_too_long",
                    f"Each recording can be at most {settings.max_duration_sec // 60} minutes.",
                )
            media.put_file(rel, tmp, mime)
            stored = True
            # Re-check limit inside the write lock so two concurrent uploads cannot sneak past it.
            with db.immediate():
                lecture = store.lecture_by_id(db, lecture_id)
                if lecture is None or lecture["class_id"] != cls["id"]:
                    raise AppError(404, "not_found", "Lecture not found.")
                if _lecture_processing(db, lecture):
                    raise AppError(409, "lecture_processing", "This lecture is already being processed.")
                if _lecture_bytes(lecture_id) + size > settings.lecture_storage_bytes:
                    raise AppError(400, "lecture_storage_full", _storage_full_message())
                store.add_asset(db, asset_id, cls["id"], lecture_id, "recording", mime, rel, size)
                rec = store.add_recording(
                    db, lecture_id, uploaded_by, file_name, mime, round(duration, 3), size, asset_id, started_at
                )
            return rec
        except BaseException:
            tmp.unlink(missing_ok=True)
            if stored and rel is not None:
                media.delete(rel)
            raise

    def _storage_full_message() -> str:
        return (
            "This lecture already has as many recordings stored as it can hold for now. "
            "Lectio keeps the clearest ones and frees up room once the notes are published."
        )

    def _lecture_bytes(lecture_id: str, include_open_uploads: bool = False) -> int:
        row = db.execute(
            "SELECT COALESCE(SUM(size_bytes), 0) AS n FROM recordings WHERE lecture_id = ? AND discarded_at IS NULL",
            (lecture_id,),
        ).fetchone()
        total = int(row["n"])
        if include_open_uploads:
            total += sum(session.size_bytes for session in uploads.open_sessions(lecture_id))
        return total

    def _guard_new_recording(request: Request, lecture: dict, lecture_id: str, size: int = 0) -> None:
        """Anyone in the class may add a recording. These limits only protect storage."""
        if _lecture_processing(db, lecture):
            raise AppError(409, "lecture_processing", "This lecture is already being processed.")
        if _lecture_bytes(lecture_id, include_open_uploads=True) + size > settings.lecture_storage_bytes:
            raise AppError(400, "lecture_storage_full", _storage_full_message())
        wait = limiter.hit(f"lecture-upload:{lecture_id}", settings.lecture_upload_rate, settings.lecture_upload_window_sec)
        if wait is not None:
            raise AppError(
                429, "rate_limited", "This lecture is getting a lot of recordings at once. Wait a few minutes and try again.",
                retryable=True, headers={"Retry-After": str(wait)},
            )

    def _sweep(lecture_id: str) -> None:
        try:
            retention.sweep_lecture(db, media, settings, lecture_id)
        except Exception:  # tidying up must never break a read
            logging.getLogger("lectio").warning("recording sweep failed for %s", lecture_id, exc_info=True)

    @app.post("/v1/lectures/{lecture_id}/recordings", status_code=201)
    async def upload_recording(
        request: Request,
        lecture_id: str,
        file: UploadFile = File(...),
        uploadedBy: str = Form(...),
        startedAt: str | None = Form(None),
    ):
        cls, lecture = _require_lecture(request, lecture_id)
        started_at = _clean_time(startedAt, "startedAt")
        uploaded_by = _actor(request)["name"] or _clean_text(uploadedBy, "uploadedBy", max_len=80)
        declared = request.headers.get("content-length")
        _guard_new_recording(request, lecture, lecture_id, int(declared) if declared and declared.isdigit() else 0)
        tmp, size, head = await _stream_to_temp(request, file, settings.max_upload_bytes, tmp_dir)
        original_name = _safe_filename(file.filename, "recording")
        rec = await run_in_threadpool(
            _register_recording, cls, lecture_id, tmp, head, size, uploaded_by, original_name, started_at
        )
        return {"recording": serialize_recording(rec, None)}

    # ---- Chunked, resumable uploads (for full-length lectures) ----

    def _upload_view(session: UploadSession) -> dict:
        return {
            "id": session.id,
            "lectureId": session.lecture_id,
            "fileName": session.file_name,
            "sizeBytes": session.size_bytes,
            "receivedBytes": session.received_bytes,
            "chunkBytes": settings.max_chunk_bytes,
        }

    def _require_upload(request: Request, upload_id: str) -> tuple[dict, UploadSession]:
        cls = _actor(request)["class"]
        session = uploads.get(upload_id)
        if session is None or session.class_id != cls["id"]:
            raise AppError(404, "not_found", "Upload not found.")
        return cls, session

    @app.post("/v1/lectures/{lecture_id}/uploads", status_code=201)
    async def start_upload(request: Request, lecture_id: str):
        cls, lecture = _require_lecture(request, lecture_id)
        body = await _optional_json(request)
        uploaded_by = _actor(request)["name"] or _clean_text(body.get("uploadedBy"), "uploadedBy", max_len=80)
        file_name = _safe_filename(_clean_text(body.get("fileName"), "fileName", max_len=300), "recording")
        size = body.get("sizeBytes")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise AppError(400, "invalid_request", "sizeBytes must be a positive integer.")
        if size > settings.max_upload_bytes:
            raise AppError(
                400, "file_too_large", f"The file is larger than the {_mb(settings.max_upload_bytes)} MB limit."
            )
        _guard_new_recording(request, lecture, lecture_id, size)
        uploads.purge_expired()
        open_here = uploads.open_sessions(lecture_id)
        if len(open_here) >= settings.lecture_open_uploads or sum(
            1 for session in open_here if session.uploaded_by == uploaded_by
        ) >= settings.member_open_uploads:
            raise AppError(
                409, "too_many_uploads", "Too many unfinished uploads for this lecture. Cancel one and try again.",
            )
        session = uploads.create(cls["id"], lecture_id, uploaded_by, file_name, size)
        return {"upload": _upload_view(session)}

    @app.get("/v1/uploads/{upload_id}")
    def get_upload(request: Request, upload_id: str):
        _, session = _require_upload(request, upload_id)
        return {"upload": _upload_view(session)}

    @app.put("/v1/uploads/{upload_id}")
    async def put_upload_chunk(request: Request, upload_id: str, offset: int = Query(..., ge=0)):
        _, session = _require_upload(request, upload_id)
        lock = upload_locks.setdefault(upload_id, asyncio.Lock())
        async with lock:
            session = uploads.get(upload_id)
            if session is None:
                raise AppError(404, "not_found", "Upload not found.")
            if offset != session.received_bytes:
                raise AppError(
                    409,
                    "upload_offset_mismatch",
                    f"Expected offset {session.received_bytes}. Resume from there.",
                    details={"receivedBytes": session.received_bytes},
                )
            remaining = session.size_bytes - session.received_bytes
            allowed = min(settings.max_chunk_bytes, remaining)
            header = request.headers.get("content-length")
            if header and header.isdigit() and int(header) > allowed:
                raise AppError(400, "file_too_large", "This chunk is larger than the allowed chunk size.")
            part = uploads.part_path(upload_id)
            written = 0
            try:
                with part.open("ab") as out:
                    async for piece in request.stream():
                        written += len(piece)
                        if written > allowed:
                            raise AppError(
                                400, "file_too_large", "This chunk is larger than the allowed chunk size."
                            )
                        out.write(piece)
                if written == 0:
                    raise AppError(400, "invalid_request", "The chunk is empty.")
            except BaseException:
                # Roll back a partial chunk so the offset stays exact and the client can retry.
                with part.open("r+b") as out:
                    out.truncate(session.received_bytes)
                raise
            session = uploads.get(upload_id)
        return {"upload": _upload_view(session)}

    @app.post("/v1/uploads/{upload_id}/complete", status_code=201)
    async def complete_upload(request: Request, upload_id: str):
        cls, session = _require_upload(request, upload_id)
        started_at = _clean_time((await _optional_json(request)).get("startedAt"), "startedAt")
        lock = upload_locks.setdefault(upload_id, asyncio.Lock())
        async with lock:
            session = uploads.get(upload_id)
            if session is None:
                raise AppError(404, "not_found", "Upload not found.")
            if session.received_bytes != session.size_bytes:
                raise AppError(
                    409,
                    "upload_incomplete",
                    f"Received {session.received_bytes} of {session.size_bytes} bytes.",
                    details={"receivedBytes": session.received_bytes},
                )
            lecture = store.lecture_by_id(db, session.lecture_id)
            if lecture is None or lecture["class_id"] != cls["id"]:
                uploads.discard(upload_id)
                raise AppError(404, "not_found", "Lecture not found.")
            part = uploads.part_path(upload_id)
            with part.open("rb") as handle:
                head = handle.read(HEAD_BYTES)
            try:
                rec = await run_in_threadpool(
                    _register_recording, cls, session.lecture_id, part, head,
                    session.size_bytes, session.uploaded_by, session.file_name, started_at,
                )
            finally:
                # Success consumed the part file. On failure it is deleted too, so start a new upload.
                uploads.discard(upload_id)
                upload_locks.pop(upload_id, None)
        return {"recording": serialize_recording(rec, None)}

    @app.delete("/v1/uploads/{upload_id}", status_code=204)
    def cancel_upload(request: Request, upload_id: str):
        _require_upload(request, upload_id)
        uploads.discard(upload_id)
        upload_locks.pop(upload_id, None)
        return Response(status_code=204)

    def _photo_view(lecture_id: str, photo_id: str) -> dict:
        lecture = store.lecture_by_id(db, lecture_id)
        recs = store.recordings_for(db, lecture_id)
        placed = store.placed_photos(lecture, recs, store.photos_for(db, lecture_id))
        return next(p for p in placed if p["id"] == photo_id)

    def _require_photo(request: Request, photo_id: str, action: str) -> tuple[dict, dict]:
        """The uploader, an editor or the owner may change or remove a photo."""
        actor = _actor(request)
        photo = store.photo_by_id(db, photo_id)
        lecture = store.lecture_by_id(db, photo["lecture_id"]) if photo else None
        if photo is None or lecture is None or lecture["class_id"] != actor["class"]["id"]:
            raise AppError(404, "not_found", "Photo not found.")
        is_editor = store.ROLE_RANK[actor["role"]] >= store.ROLE_RANK["editor"]
        who = actor["name"] or "Class member"
        if not is_editor and (photo.get("uploaded_by") or "Class member") != who:
            raise AppError(
                403, "forbidden", f"Only the person who added a photo, or an editor, can {action}.",
                details={"requiredRole": "editor", "yourRole": actor["role"]},
            )
        return photo, lecture

    @app.post("/v1/lectures/{lecture_id}/photos", status_code=201)
    async def upload_photo(
        request: Request,
        background: BackgroundTasks,
        lecture_id: str,
        file: UploadFile = File(...),
        timestampSec: str | None = Form(None),
        caption: str | None = Form(None),
        capturedAt: str | None = Form(None),
        tzOffsetMinutes: str | None = Form(None),
    ):
        cls, lecture = _require_lecture(request, lecture_id)
        if _lecture_processing(db, lecture):
            raise AppError(409, "lecture_processing", "This lecture is already being processed.")
        timestamp = None
        if timestampSec is not None and timestampSec.strip() != "":
            timestamp = _finite_float(timestampSec, "timestampSec")
            if timestamp < 0:
                raise AppError(400, "invalid_request", "timestampSec cannot be negative.")
        client_taken = _clean_time(capturedAt, "capturedAt")
        tz_minutes = None
        if tzOffsetMinutes is not None and tzOffsetMinutes.strip() != "":
            tz_minutes = int(_finite_float(tzOffsetMinutes, "tzOffsetMinutes"))
            if abs(tz_minutes) > 14 * 60:
                raise AppError(400, "invalid_request", "tzOffsetMinutes is out of range.")
        cap = _clean_text(caption, "caption", max_len=300, required=False) or None
        tmp, size, head = await _stream_to_temp(request, file, settings.max_photo_bytes, tmp_dir)
        try:
            try:
                mime = sniff_image(head)
            except SniffError as exc:
                raise AppError(400, "unsupported_type", exc.message) from exc
            asset_id = new_id("ast")
            rel = storage.asset_rel_path(cls["id"], asset_id, mime)
            # Read the camera time from the temporary file, then hand the file to the media store.
            exif = photos_mod.read_exif_time(tmp) if mime == "image/jpeg" else None
            await run_in_threadpool(media.put_file, rel, tmp, mime)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        taken, source = photos_mod.capture_time(exif, client_taken, tz_minutes)
        original_name = _safe_filename(file.filename, "photo")
        with db.immediate():
            lecture = store.lecture_by_id(db, lecture_id)
            if lecture is None or lecture["class_id"] != cls["id"]:
                media.delete(rel)
                raise AppError(404, "not_found", "Lecture not found.")
            if _lecture_processing(db, lecture):
                media.delete(rel)
                raise AppError(409, "lecture_processing", "This lecture is already being processed.")
            store.add_asset(db, asset_id, cls["id"], lecture_id, "photo", mime, rel, size)
            photo = store.add_photo(
                db, lecture_id, original_name, mime, timestamp, cap, asset_id,
                uploaded_by=_actor(request)["name"] or "Class member",
                captured_at=taken.isoformat().replace("+00:00", "Z") if taken else None,
                capture_source=source,
            )
            if board_reading_on:
                store.set_board_result(db, photo["id"], "pending")
        if board_reading_on:
            background.add_task(_read_board, photo["id"])
        return {"photo": _photo_view(lecture_id, photo["id"])}

    def _read_board(photo_id: str) -> None:
        """Ask the board reader what the photo says and save the answer. Never raises."""
        try:
            photo = store.photo_by_id(db, photo_id)
            asset = store.asset_by_id(db, photo["asset_id"]) if photo else None
            if photo is None or asset is None:
                return
            try:
                with media.local_copy(asset["rel_path"]) as path:
                    result = reader.read(path, photo["mime_type"])
            except ProviderNotConfigured:
                with db.immediate():
                    if store.photo_by_id(db, photo_id):
                        store.set_board_result(db, photo_id, "failed")
                return
            status, text = ("read", result["text"]) if result.get("readable") else ("unreadable", None)
            with db.immediate():
                if store.photo_by_id(db, photo_id):
                    store.set_board_result(db, photo_id, status, text)
        except ProviderError as exc:
            log.warning("board photo %s was not read: %s", photo_id, exc.message)
            with db.immediate():
                if store.photo_by_id(db, photo_id):
                    store.set_board_result(db, photo_id, "failed")
        except Exception:  # noqa: BLE001 - a background read must never take the service down
            log.warning("board photo %s was not read", photo_id, exc_info=True)

    @app.post("/v1/photos/{photo_id}/read")
    async def read_board_photo(request: Request, photo_id: str):
        """Read (or read again) the words on a board photo. Needs the uploader or an editor."""
        photo, _lecture = _require_photo(request, photo_id, "read it")
        if not board_reading_on:
            raise AppError(503, "provider_not_configured", "Reading board photos is not set up yet.")
        with db.immediate():
            store.set_board_result(db, photo_id, "pending")
        await run_in_threadpool(_read_board, photo_id)
        return {"photo": _photo_view(photo["lecture_id"], photo_id)}

    @app.get("/v1/ai/status")
    def ai_status():
        """Which AI helpers are switched on. Only yes or no, never a key."""
        return {
            "transcription": settings.provider_configured or provider is not None,
            "notes": settings.provider_configured or provider is not None,
            "boardReading": board_reading_on,
        }

    @app.patch("/v1/photos/{photo_id}")
    async def update_photo(request: Request, photo_id: str):
        photo, _lecture = _require_photo(request, photo_id, "change it")
        body = await _optional_json(request)
        set_time = "timestampSec" in body
        seconds = None
        if set_time and body["timestampSec"] is not None:
            value = body["timestampSec"]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf"):
                raise AppError(400, "invalid_request", "timestampSec must be a number or null.")
            if value < 0:
                raise AppError(400, "invalid_request", "timestampSec cannot be negative.")
            seconds = float(value)
        set_caption = "caption" in body
        cap = _clean_text(body.get("caption"), "caption", max_len=300, required=False) or None if set_caption else None
        if not set_time and not set_caption:
            raise AppError(400, "invalid_request", "Send timestampSec or caption.")
        with db.immediate():
            if store.photo_by_id(db, photo_id) is None:
                raise AppError(404, "not_found", "Photo not found.")
            store.update_photo(db, photo_id, timestamp_sec=seconds, set_time=set_time, caption=cap, set_caption=set_caption)
        return {"photo": _photo_view(photo["lecture_id"], photo_id)}

    @app.delete("/v1/photos/{photo_id}", status_code=204)
    def delete_photo(request: Request, photo_id: str):
        _require_photo(request, photo_id, "remove it")
        with db.immediate():
            store.delete_photo(db, media, photo_id)
        return Response(status_code=204)

    # ---- GraphSense: graphs from typed numbers, with a sound and a description ----

    def _graph_view(lecture_id: str, graph_id: str) -> dict:
        lecture = store.lecture_by_id(db, lecture_id)
        recs = store.recordings_for(db, lecture_id)
        photos_out = store.placed_photos(lecture, recs, store.photos_for(db, lecture_id))
        return next(g for g in store.placed_graphs(db, lecture, photos_out) if g["id"] == graph_id)

    def _require_graph(request: Request, graph_id: str, action: str) -> tuple[dict, dict]:
        """The person who added a graph, an editor or the owner may change or remove it."""
        actor = _actor(request)
        graph = store.graph_by_id(db, graph_id)
        lecture = store.lecture_by_id(db, graph["lecture_id"]) if graph else None
        if graph is None or lecture is None or lecture["class_id"] != actor["class"]["id"]:
            raise AppError(404, "not_found", "Graph not found.")
        is_editor = store.ROLE_RANK[actor["role"]] >= store.ROLE_RANK["editor"]
        who = actor["name"] or "Class member"
        if not is_editor and (graph.get("created_by") or "Class member") != who:
            raise AppError(
                403, "forbidden", f"Only the person who added a graph, or an editor, can {action}.",
                details={"requiredRole": "editor", "yourRole": actor["role"]},
            )
        return graph, lecture

    def _graph_moment(body: dict) -> float | None:
        value = body.get("timestampSec")
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf"):
            raise AppError(400, "invalid_request", "timestampSec must be a number or null.")
        if value < 0:
            raise AppError(400, "invalid_request", "timestampSec cannot be negative.")
        return float(value)

    def _graph_photo(lecture_id: str, value: Any) -> str | None:
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise AppError(400, "invalid_request", "photoId must be a string or null.")
        photo = store.photo_by_id(db, value)
        if photo is None or photo["lecture_id"] != lecture_id:
            raise AppError(400, "invalid_photo", "That photo is not part of this lecture.")
        return value

    @app.post("/v1/lectures/{lecture_id}/graphs", status_code=201)
    async def create_graph(request: Request, lecture_id: str):
        cls, _lecture = _require_lecture(request, lecture_id)
        body = await _optional_json(request)
        title = _clean_text(body.get("title"), "title", max_len=120)
        x_label = _clean_text(body.get("xLabel"), "xLabel", max_len=60, required=False)
        y_label = _clean_text(body.get("yLabel"), "yLabel", max_len=60, required=False)
        note = _clean_text(body.get("note"), "note", max_len=500, required=False)
        try:
            points = graphsense.clean_points(body.get("points"))
        except graphsense.GraphError as exc:
            raise AppError(400, "invalid_graph", str(exc)) from exc
        moment = _graph_moment(body)
        photo_id = _graph_photo(lecture_id, body.get("photoId"))
        summary = graphsense.describe(title, x_label, y_label, points)
        data, seconds = await run_in_threadpool(graphsense.render_wav, points)
        asset_id = new_id("ast")
        rel = storage.asset_rel_path(cls["id"], asset_id, "audio/wav")
        await run_in_threadpool(media.put_bytes, rel, data, "audio/wav")
        try:
            with db.immediate():
                lecture = store.lecture_by_id(db, lecture_id)
                if lecture is None or lecture["class_id"] != cls["id"]:
                    raise AppError(404, "not_found", "Lecture not found.")
                if len(store.graphs_for(db, lecture_id)) >= store.MAX_GRAPHS_PER_LECTURE:
                    raise AppError(
                        400, "graph_limit",
                        f"A lecture can have at most {store.MAX_GRAPHS_PER_LECTURE} graphs. Remove one first.",
                    )
                if photo_id and store.photo_by_id(db, photo_id) is None:
                    raise AppError(400, "invalid_photo", "That photo is not part of this lecture.")
                store.add_asset(db, asset_id, cls["id"], lecture_id, "graph_sound", "audio/wav", rel, len(data))
                graph = store.add_graph(
                    db, lecture_id, title=title, x_label=x_label or None, y_label=y_label or None,
                    points=points, note=note or None, timestamp_sec=moment, photo_id=photo_id,
                    summary=summary, asset_id=asset_id, sound_duration_sec=seconds,
                    created_by=_actor(request)["name"] or "Class member",
                )
        except BaseException:
            await run_in_threadpool(media.delete, rel)
            raise
        return {"graph": _graph_view(lecture_id, graph["id"])}

    @app.patch("/v1/graphs/{graph_id}")
    async def update_graph(request: Request, graph_id: str):
        graph, lecture = _require_graph(request, graph_id, "change it")
        cls = _actor(request)["class"]
        body = await _optional_json(request)
        known = {"title", "xLabel", "yLabel", "points", "note", "timestampSec", "photoId"}
        if not (set(body) & known):
            raise AppError(400, "invalid_request", "Send at least one field to change.")
        fields: dict = {}
        if "title" in body:
            fields["title"] = _clean_text(body.get("title"), "title", max_len=120)
        if "xLabel" in body:
            fields["x_label"] = _clean_text(body.get("xLabel"), "xLabel", max_len=60, required=False) or None
        if "yLabel" in body:
            fields["y_label"] = _clean_text(body.get("yLabel"), "yLabel", max_len=60, required=False) or None
        if "note" in body:
            fields["note"] = _clean_text(body.get("note"), "note", max_len=500, required=False) or None
        if "timestampSec" in body:
            fields["timestamp_sec"] = _graph_moment(body)
        if "photoId" in body:
            fields["photo_id"] = _graph_photo(lecture["id"], body.get("photoId"))
        from .db import dumps, loads

        points = loads(graph["points_json"])
        points_changed = False
        if "points" in body:
            try:
                points = graphsense.clean_points(body.get("points"))
            except graphsense.GraphError as exc:
                raise AppError(400, "invalid_graph", str(exc)) from exc
            fields["points_json"] = dumps(points)
            points_changed = True
        text_changed = points_changed or {"title", "x_label", "y_label"} & set(fields)
        if text_changed:
            fields["summary"] = graphsense.describe(
                fields.get("title", graph["title"]),
                fields.get("x_label", graph.get("x_label")) or "",
                fields.get("y_label", graph.get("y_label")) or "",
                points,
            )
        new_rel = None
        old_asset = None
        if points_changed:
            data, seconds = await run_in_threadpool(graphsense.render_wav, points)
            new_asset_id = new_id("ast")
            new_rel = storage.asset_rel_path(cls["id"], new_asset_id, "audio/wav")
            await run_in_threadpool(media.put_bytes, new_rel, data, "audio/wav")
            fields["asset_id"] = new_asset_id
            fields["sound_duration_sec"] = seconds
        try:
            with db.immediate():
                if store.graph_by_id(db, graph_id) is None:
                    raise AppError(404, "not_found", "Graph not found.")
                if new_rel:
                    old_asset = store.asset_by_id(db, graph["asset_id"])
                    store.add_asset(db, fields["asset_id"], cls["id"], lecture["id"], "graph_sound", "audio/wav", new_rel, len(data))
                store.update_graph(db, graph_id, fields)
                if new_rel:
                    db.execute("DELETE FROM assets WHERE id = ?", (graph["asset_id"],))
        except BaseException:
            if new_rel:
                await run_in_threadpool(media.delete, new_rel)
            raise
        if old_asset:
            await run_in_threadpool(media.delete, old_asset["rel_path"])
        return {"graph": _graph_view(lecture["id"], graph_id)}

    @app.delete("/v1/graphs/{graph_id}", status_code=204)
    def delete_graph(request: Request, graph_id: str):
        _require_graph(request, graph_id, "remove it")
        with db.immediate():
            store.delete_graph(db, media, graph_id)
        return Response(status_code=204)

    def _review_flag(body: dict) -> bool:
        value = body.get("review", False)
        if not isinstance(value, bool):
            raise AppError(400, "invalid_request", "review must be true or false.")
        return value

    def _enqueue_process(
        lecture: dict, recording_id: str | None, *, is_reprocess: bool, hold_for_review: bool = False
    ) -> dict:
        latest = store.latest_job(db, lecture["id"])
        with db.immediate():
            lecture = store.lecture_by_id(db, lecture["id"])
            latest = store.latest_job(db, lecture["id"])
            if store.job_is_active(latest):
                if is_reprocess:
                    raise AppError(409, "lecture_processing", "This lecture is already being processed.")
                return serialize_job(latest)
            if (
                not is_reprocess
                and lecture["status"] == "ready"
                and lecture["revision"] >= 1
            ):
                return serialize_job(latest)
            recs = store.recordings_for(db, lecture["id"])
            if not recs:
                raise AppError(400, "no_recordings", "Upload at least one recording before processing.")
            rec_ids = {r["id"] for r in recs}
            target = recording_id
            mode = None
            explanation = None
            if is_reprocess and target is None:
                if latest and latest.get("target_recording_id"):
                    target = latest["target_recording_id"]
                else:
                    from .db import loads

                    published = loads(lecture.get("selection_json")) or {}
                    target = published.get("recordingId")
            if target is not None and target not in rec_ids:
                raise AppError(400, "invalid_recording", "That recording is not part of this lecture.")
            if target is not None:
                mode = "manual"
                explanation = audio.manual_explanation()
            next_revision = (lecture["revision"] or 0) + 1
            job = store.create_job(db, lecture["id"], next_revision, target, review=hold_for_review)
            if target is not None:
                store.set_pending(db, lecture["id"], target, mode, explanation)
        runner.submit(job["id"])
        return serialize_job(store.job_by_id(db, job["id"]))

    @app.post("/v1/lectures/{lecture_id}/process", status_code=202)
    async def process_lecture(request: Request, lecture_id: str):
        _cls, lecture = _require_lecture(request, lecture_id)
        _require_role(request, "editor", "publish notes")
        body = await _optional_json(request)
        recording_id = body.get("recordingId")
        if recording_id is not None:
            recording_id = _clean_text(recording_id, "recordingId", max_len=80)
        job = _enqueue_process(
            lecture, recording_id, is_reprocess=False, hold_for_review=_review_flag(body)
        )
        return {"job": job}

    @app.post("/v1/lectures/{lecture_id}/reprocess", status_code=202)
    async def reprocess_lecture(request: Request, lecture_id: str):
        _cls, lecture = _require_lecture(request, lecture_id)
        _require_role(request, "editor", "publish notes")
        body = await _optional_json(request)
        recording_id = body.get("recordingId")
        if recording_id is not None:
            recording_id = _clean_text(recording_id, "recordingId", max_len=80)
        job = _enqueue_process(
            lecture, recording_id, is_reprocess=True, hold_for_review=_review_flag(body)
        )
        return {"job": job}

    # ---- editor review of a processed lesson, before it is published ----

    def _editor_lecture(request: Request, lecture_id: str, action: str) -> dict:
        _cls, lecture = _require_lecture(request, lecture_id)
        _require_role(request, "editor", action)
        return lecture

    def _review_payload(lecture: dict) -> dict:
        draft = store.draft_for(lecture)
        return {"review": review.review_detail(draft, lecture["revision"] or 0)}

    @app.get("/v1/lectures/{lecture_id}/review")
    def get_review(request: Request, lecture_id: str):
        lecture = _editor_lecture(request, lecture_id, "open the review")
        if store.draft_for(lecture) is None:
            raise AppError(404, "no_review", "There is nothing waiting for review.")
        return _review_payload(lecture)

    @app.put("/v1/lectures/{lecture_id}/review/markers")
    async def put_review_markers(request: Request, lecture_id: str):
        lecture = _editor_lecture(request, lecture_id, "edit unclear-audio markers")
        body = await _optional_json(request)
        with db.immediate():
            lecture = store.lecture_by_id(db, lecture_id)
            draft = store.draft_for(lecture)
            if draft is None:
                raise AppError(404, "no_review", "There is nothing waiting for review.")
            if _lecture_processing(db, lecture):
                raise AppError(409, "lecture_processing", "This lecture is being processed. Try again when it finishes.")
            draft["markers"] = review.apply_marker_edits(
                body.get("markers"), draft["transcript"], draft["markers"]
            )
            store.set_draft(db, lecture_id, draft)
            lecture = store.lecture_by_id(db, lecture_id)
        return _review_payload(lecture)

    @app.post("/v1/lectures/{lecture_id}/review/publish")
    async def publish_review(request: Request, lecture_id: str):
        lecture = _editor_lecture(request, lecture_id, "publish notes")
        actor = _actor(request)
        body = await _optional_json(request)
        anyway = body.get("anyway", False)
        if not isinstance(anyway, bool):
            raise AppError(400, "invalid_request", "anyway must be true or false.")
        with db.immediate():
            lecture = store.lecture_by_id(db, lecture_id)
            draft = store.draft_for(lecture)
            if draft is None:
                raise AppError(404, "no_review", "There is nothing waiting for review.")
            if _lecture_processing(db, lecture):
                raise AppError(409, "lecture_processing", "This lecture is being processed. Try again when it finishes.")
            if (lecture["revision"] or 0) != draft["baseRevision"]:
                raise AppError(
                    409,
                    "stale_review",
                    "A newer version was published after this review was prepared. Discard it and process again.",
                )
            markers = draft["markers"]
            if markers and not anyway:
                raise AppError(
                    409,
                    "unclear_audio_markers",
                    f"{len(markers)} passage{'s' if len(markers) != 1 else ''} still marked as unclear. "
                    "Clear the markers, or publish anyway.",
                    details={"markerCount": len(markers)},
                )
            recording_ids = {r["id"] for r in store.recordings_for(db, lecture_id)}
            chosen = draft["selection"]["recordingId"]
            if chosen not in recording_ids:
                raise AppError(409, "stale_review", "The recording used for this review is no longer part of the lesson.")
            job = store.job_by_id(db, draft["jobId"]) or store.create_job(db, lecture_id, draft["revision"])
            job = {**job, "revision": draft["revision"]}
            store.publish_success(
                db,
                lecture,
                job,
                selection=draft["selection"],
                cleanup=draft["cleanup"],
                transcript=draft["transcript"],
                notes=draft["notes"],
                questions=draft["questions"],
                selected_recording_id=chosen,
                selection_reason=draft["selectionReason"],
                export_size_bytes=None,
                markers=markers,
                published_by=actor["name"],
            )
            lecture = store.lecture_by_id(db, lecture_id)
        cls = store.class_by_id(db, lecture["class_id"])
        return {"lecture": _lecture_payload(request, lecture, cls["course_code"])}

    @app.delete("/v1/lectures/{lecture_id}/review", status_code=204)
    def discard_review(request: Request, lecture_id: str):
        lecture = _editor_lecture(request, lecture_id, "discard a review")
        with db.immediate():
            if _lecture_processing(db, store.lecture_by_id(db, lecture_id)):
                raise AppError(409, "lecture_processing", "This lecture is being processed. Try again when it finishes.")
            store.discard_draft(db, lecture_id)
        return Response(status_code=204)

    # ---- note flags: members report a note, editors close the flag ----

    def _published_note(lecture: dict, note_id: str) -> dict:
        from .db import loads

        notes = loads(lecture.get("notes_json")) or {}
        for section in notes.get("sections") or []:
            if section.get("id") == note_id:
                return section
        raise AppError(404, "note_not_found", "That note is not part of the published version.")

    @app.post("/v1/lectures/{lecture_id}/flags", status_code=201)
    async def create_flag(request: Request, lecture_id: str):
        _cls, lecture = _require_lecture(request, lecture_id)
        actor = _actor(request)
        body = await _optional_json(request)
        note_id = _clean_text(body.get("noteId"), "noteId", max_len=80)
        reason = _clean_text(body.get("reason"), "reason", max_len=30)
        if reason not in store.FLAG_REASONS:
            raise AppError(400, "invalid_request", f"reason must be one of: {', '.join(store.FLAG_REASONS)}.")
        comment = " ".join(str(body.get("comment") or "").split())[:500]
        who = actor["name"] or "Class member"
        with db.immediate():
            lecture = store.lecture_by_id(db, lecture_id)
            if (lecture["revision"] or 0) < 1:
                raise AppError(409, "not_published", "Notes can be flagged once they are published.")
            note = _published_note(lecture, note_id)
            if store.open_flag_exists(db, lecture_id, note_id, who):
                raise AppError(409, "already_flagged", "You have already flagged this note. An editor has not closed it yet.")
            if store.count_open_flags_by(db, lecture_id, who) >= store.MAX_OPEN_FLAGS_PER_MEMBER:
                raise AppError(429, "too_many_flags", "You have many open flags on this lesson. Wait for an editor to review them.")
            flag = store.create_flag(db, lecture, note, who, reason, comment)
        return {"flag": store.serialize_flag(flag)}

    @app.get("/v1/lectures/{lecture_id}/flags")
    def list_flags(request: Request, lecture_id: str, status: str = Query("open")):
        _require_lecture(request, lecture_id)
        actor = _actor(request)
        if status not in {"open", "resolved", "all"}:
            raise AppError(400, "invalid_request", "status must be open, resolved or all.")
        editor = store.ROLE_RANK[actor["role"]] >= store.ROLE_RANK["editor"]
        rows = store.flags_for_lecture(
            db,
            lecture_id,
            status=None if status == "all" else status,
            created_by=None if editor else (actor["name"] or "Class member"),
        )
        return {"flags": [store.serialize_flag(r) for r in rows]}

    @app.post("/v1/lectures/{lecture_id}/flags/{flag_id}/resolve")
    async def resolve_flag(request: Request, lecture_id: str, flag_id: str):
        _require_lecture(request, lecture_id)
        actor = _require_role(request, "editor", "close a flag")
        body = await _optional_json(request)
        outcome = _clean_text(body.get("outcome"), "outcome", max_len=30)
        if outcome not in store.FLAG_OUTCOMES:
            raise AppError(400, "invalid_request", f"outcome must be one of: {', '.join(store.FLAG_OUTCOMES)}.")
        note = " ".join(str(body.get("note") or "").split())[:280]
        with db.immediate():
            flag = store.flag_by_id(db, flag_id)
            if flag is None or flag["lecture_id"] != lecture_id:
                raise AppError(404, "not_found", "Flag not found.")
            if flag["status"] != "open":
                raise AppError(409, "already_resolved", "This flag is already closed.")
            flag = store.resolve_flag(db, flag_id, outcome, note, actor["name"])
        return {"flag": store.serialize_flag(flag)}

    @app.get("/v1/lectures/{lecture_id}/version")
    def lecture_version(lecture_id: str):
        """Public on purpose: only the revision number and publish time, behind an unguessable id.

        A saved study pack calls this to learn whether a newer version exists. It can be opened
        from a file on a phone or laptop, so any origin may read it, and no credentials are sent.
        """
        lecture = store.lecture_by_id(db, lecture_id)
        if lecture is None:
            raise AppError(404, "not_found", "Lecture not found.")
        return JSONResponse(
            {"lectureId": lecture_id, "revision": lecture["revision"] or 0, "publishedAt": lecture.get("published_at")},
            headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"},
        )

    @app.get("/v1/lectures/{lecture_id}/job")
    def get_job(request: Request, lecture_id: str):
        _cls, lecture = _require_lecture(request, lecture_id)
        job = None
        if lecture.get("current_job_id"):
            job = store.job_by_id(db, lecture["current_job_id"])
        if job is None:
            job = store.latest_job(db, lecture_id)
        return {"job": serialize_job(job)}

    @app.get("/v1/lectures/{lecture_id}/export")
    def export_lecture(request: Request, lecture_id: str):
        cls, lecture = _require_lecture(request, lecture_id)
        data = exporter.build_zip(
            db,
            lecture,
            cls["course_code"],
            media,
            settings.offline_reader_dir,
            public_url=settings.public_url or str(request.base_url).rstrip("/"),
        )
        with db.immediate():
            store.set_export_size(db, lecture_id, len(data))
        filename = f"lectio-{lecture_id}.zip"
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/v1/media/{asset_id}")
    def get_media(request: Request, asset_id: str):
        cls = _actor(request)["class"]
        asset = store.asset_by_id(db, asset_id)
        if asset is None or asset["class_id"] != cls["id"]:
            raise AppError(404, "not_found", "Asset not found.")
        try:
            data = media.get_bytes(asset["rel_path"])
        except (ValueError, FileNotFoundError) as exc:
            raise AppError(404, "not_found", "Asset not found.") from exc
        return Response(content=data, media_type=asset["mime_type"])

    return app

