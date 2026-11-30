"""Environment-backed settings. Secrets are never logged or written back to disk."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            value = value[1:-1]
        os.environ[key] = value


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def _role_env(name: str, default: str) -> str:
    value = (os.environ.get(name) or default).strip().lower()
    if value not in {"member", "editor", "owner"}:
        raise RuntimeError(f"{name} must be member, editor or owner")
    return value


def _bool_env(name: str, default: bool = False) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if raw == "":
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} must be 1 or 0")


def _choice_env(name: str, default: str, allowed: set[str]) -> str:
    value = (os.environ.get(name) or default).strip().lower()
    if value not in allowed:
        raise RuntimeError(f"{name} must be one of: {', '.join(sorted(allowed))}")
    return value


def _origins(raw: str) -> tuple[str, ...]:
    items = []
    for part in raw.split(","):
        origin = part.strip()
        if not origin:
            continue
        if origin == "*":
            raise RuntimeError("CORS_ORIGINS cannot be a wildcard")
        items.append(origin)
    return tuple(items)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    offline_reader_dir: Path
    cors_origins: tuple[str, ...]
    keep_recordings: int
    max_upload_bytes: int
    max_duration_sec: int
    groq_api_key: str | None = field(repr=False)
    groq_transcribe_model: str
    groq_chat_model: str
    groq_timeout_sec: float
    duration_tolerance_sec: float
    gemini_api_key: str | None = field(repr=False, default=None)
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_timeout_sec: float = 60.0
    max_photo_bytes: int = 20 * 1024 * 1024
    max_chunk_bytes: int = 8 * 1024 * 1024
    upload_session_ttl_sec: int = 24 * 3600
    transcribe_chunk_sec: int = 600
    # Role given to a request that carries only the class invitation (no personal member token).
    # member is the safe default. Set editor or owner only while older clients are being replaced.
    legacy_invite_role: str = "member"
    # Lowest role that may add, change or remove the courses of a class (editor by default).
    course_role: str = "editor"
    # Public address of this service, written into study packs so they can check for a newer version.
    public_url: str | None = None
    # Hosted persistence. Both are off by default: SQLite and the local data directory are used.
    # repr=False keeps the connection string and the key out of logs and tracebacks.
    database_url: str | None = field(default=None, repr=False)
    supabase_url: str | None = None
    supabase_service_key: str | None = field(default=None, repr=False)
    supabase_bucket: str = "lectio-media"
    # Supabase Free refuses objects above 50 MB, so a larger file is stored as several parts.
    storage_part_bytes: int = 40 * 1024 * 1024
    # Optional sign-in with Google through Supabase Auth. Off until LECTIO_AUTH_GOOGLE=1 and the
    # Google provider is switched on in the Supabase dashboard. Joining a class never needs it.
    auth_google: bool = False
    # What happens to owners and editors who have not signed in: off (nothing), grace (they keep
    # the role for role_grace_days, then act as members until they sign in) or on (members at once).
    role_signin: str = "grace"
    role_grace_days: int = 30
    # Most devices one account can hold at the same time.
    max_devices: int = 3
    # Abuse limits. A campus often shares one public address, so the per address limit is generous.
    join_rate_ip: int = 40
    join_rate_class: int = 120
    account_rate_ip: int = 30
    rate_window_sec: int = 600
    # Number of trusted proxies in front of the service (Render adds one).
    proxy_hops: int = 1
    # Anyone in a class may add a recording. Lectio compares them all and keeps the clearest
    # keep_recordings; the rest are removed from storage once the pick is final and the grace
    # window has passed. The published pick is never removed.
    recording_grace_min: int = 1440
    lecture_storage_bytes: int = 600 * 1024 * 1024
    lecture_upload_rate: int = 12
    lecture_upload_window_sec: int = 3600
    lecture_open_uploads: int = 4
    member_open_uploads: int = 2

    @property
    def auth_enabled(self) -> bool:
        return bool(self.auth_google and self.supabase_url and self.supabase_service_key)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lectio.sqlite3"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def storage_backend(self) -> str:
        return "supabase" if self.supabase_url else "local"

    @property
    def database_backend(self) -> str:
        return "postgres" if self.database_url else "sqlite"

    @property
    def provider_configured(self) -> bool:
        return bool(self.groq_api_key)

    @property
    def board_reader_configured(self) -> bool:
        return bool(self.gemini_api_key)


def _clean_env(name: str) -> str | None:
    value = (os.environ.get(name) or "").strip()
    return value or None


def _postgres_url() -> str | None:
    url = _clean_env("DATABASE_URL")
    if url is None:
        return None
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if not url.startswith("postgresql://"):
        raise RuntimeError("DATABASE_URL must be a postgresql:// connection string")
    return url


def _supabase_settings() -> tuple[str | None, str | None]:
    url = _clean_env("SUPABASE_URL")
    key = _clean_env("SUPABASE_SERVICE_KEY") or _clean_env("SUPABASE_SERVICE_ROLE_KEY")
    if url is None and key is None:
        return None, None
    if url is None or key is None:
        raise RuntimeError("Set both SUPABASE_URL and SUPABASE_SERVICE_KEY, or neither")
    url = url.rstrip("/")
    if not url.startswith(("https://", "http://")):
        raise RuntimeError("SUPABASE_URL must start with https://")
    return url, key


def load_settings(data_dir: Path | None = None) -> Settings:
    _load_env_file(BACKEND_DIR / ".env")
    resolved_data = Path(data_dir) if data_dir is not None else Path(
        os.environ.get("LECTIO_DATA_DIR") or (BACKEND_DIR / "var")
    )
    reader = Path(
        os.environ.get("LECTIO_OFFLINE_READER_DIR") or (REPO_ROOT / "offline-reader")
    )
    key = _clean_env("GROQ_API_KEY")
    gemini_key = _clean_env("GEMINI_API_KEY") or _clean_env("GOOGLE_API_KEY")
    origins = _origins(
        os.environ.get(
            "CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173",
        )
    )
    supabase_url, supabase_key = _supabase_settings()
    bucket = _clean_env("SUPABASE_BUCKET") or "lectio-media"
    return Settings(
        data_dir=resolved_data,
        offline_reader_dir=reader,
        cors_origins=origins,
        keep_recordings=max(1, _int_env("LECTIO_KEEP_RECORDINGS", 3)),
        # Per audio file. 150 MB holds about 3 hours at 128 kbps, or far more as browser Opus.
        max_upload_bytes=_int_env("LECTIO_MAX_UPLOAD_BYTES", 150 * 1024 * 1024),
        # 0 means no duration cap. The size cap is the real ceiling.
        max_duration_sec=_int_env("LECTIO_MAX_DURATION_SEC", 0),
        groq_api_key=key,
        groq_transcribe_model=os.environ.get(
            "GROQ_TRANSCRIBE_MODEL", "whisper-large-v3-turbo"
        ),
        groq_chat_model=os.environ.get("GROQ_CHAT_MODEL", "openai/gpt-oss-120b"),
        groq_timeout_sec=float(os.environ.get("GROQ_TIMEOUT_SEC", "120")),
        gemini_api_key=gemini_key,
        gemini_model=_clean_env("GEMINI_MODEL") or "gemini-3.5-flash-lite",
        gemini_timeout_sec=float(os.environ.get("GEMINI_TIMEOUT_SEC", "60")),
        duration_tolerance_sec=float(os.environ.get("LECTIO_DURATION_TOLERANCE_SEC", "1.0")),
        max_photo_bytes=_int_env("LECTIO_MAX_PHOTO_BYTES", 20 * 1024 * 1024),
        max_chunk_bytes=_int_env("LECTIO_MAX_CHUNK_BYTES", 8 * 1024 * 1024),
        upload_session_ttl_sec=_int_env("LECTIO_UPLOAD_SESSION_TTL_SEC", 24 * 3600),
        transcribe_chunk_sec=_int_env("LECTIO_TRANSCRIBE_CHUNK_SEC", 600),
        legacy_invite_role=_role_env("LECTIO_LEGACY_INVITE_ROLE", "member"),
        course_role=_role_env("LECTIO_COURSE_ROLE", "editor"),
        public_url=(os.environ.get("LECTIO_PUBLIC_URL") or "").strip().rstrip("/") or None,
        database_url=_postgres_url(),
        supabase_url=supabase_url,
        supabase_service_key=supabase_key,
        supabase_bucket=bucket,
        storage_part_bytes=_int_env("LECTIO_STORAGE_PART_BYTES", 40 * 1024 * 1024),
        auth_google=_bool_env("LECTIO_AUTH_GOOGLE", False),
        role_signin=_choice_env("LECTIO_ROLE_SIGNIN", "grace", {"off", "grace", "on"}),
        role_grace_days=max(0, _int_env("LECTIO_ROLE_GRACE_DAYS", 30)),
        max_devices=max(1, _int_env("LECTIO_MAX_DEVICES", 3)),
        join_rate_ip=max(1, _int_env("LECTIO_JOIN_RATE_IP", 40)),
        join_rate_class=max(1, _int_env("LECTIO_JOIN_RATE_CLASS", 120)),
        account_rate_ip=max(1, _int_env("LECTIO_ACCOUNT_RATE_IP", 30)),
        rate_window_sec=max(1, _int_env("LECTIO_RATE_WINDOW_SEC", 600)),
        proxy_hops=max(0, _int_env("LECTIO_PROXY_HOPS", 1)),
        recording_grace_min=max(0, _int_env("LECTIO_RECORDING_GRACE_MIN", 1440)),
        lecture_storage_bytes=max(1, _int_env("LECTIO_LECTURE_STORAGE_BYTES", 600 * 1024 * 1024)),
        lecture_upload_rate=max(1, _int_env("LECTIO_LECTURE_UPLOAD_RATE", 12)),
        lecture_upload_window_sec=max(1, _int_env("LECTIO_LECTURE_UPLOAD_WINDOW_SEC", 3600)),
        lecture_open_uploads=max(1, _int_env("LECTIO_LECTURE_OPEN_UPLOADS", 4)),
        member_open_uploads=max(1, _int_env("LECTIO_MEMBER_OPEN_UPLOADS", 2)),
    )
