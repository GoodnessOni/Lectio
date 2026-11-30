"""Private media. Names are opaque asset ids only.

Two stores share one interface:

* LocalMediaStore keeps files under the data directory (the default).
* SupabaseMediaStore keeps them in a private Supabase Storage bucket, so they survive a restart
  of the host. The browser never talks to Supabase. Every download goes through the API, which
  checks the class token first, so the bucket stays private and no link can be shared by accident.

Paths inside a store are `<classId>/<assetId><ext>` and are checked by `resolve` before use.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import httpx

from .sniff import extension_for_mime

log = logging.getLogger("lectio.storage")

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_]+$")
_SAFE_FILE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9]+)?$")


def asset_rel_path(class_id: str, asset_id: str, mime: str) -> str:
    if not _SAFE_SEGMENT.fullmatch(class_id) or not _SAFE_SEGMENT.fullmatch(asset_id):
        raise ValueError("invalid media path")
    ext = extension_for_mime(mime)
    return f"{class_id}/{asset_id}{ext}"


def resolve(media_dir: Path, rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise ValueError("invalid media path")
    if rel_path.startswith("/") or rel_path.startswith("\\") or "\\" in rel_path:
        raise ValueError("invalid media path")
    parts = rel_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid media path")
    if len(parts) == 1:
        if not _SAFE_SEGMENT.fullmatch(parts[0]):
            raise ValueError("invalid media path")
    elif len(parts) == 2:
        if not _SAFE_SEGMENT.fullmatch(parts[0]) or not _SAFE_FILE.fullmatch(parts[1]):
            raise ValueError("invalid media path")
    else:
        raise ValueError("invalid media path")
    path = (media_dir / rel_path).resolve()
    root = media_dir.resolve()
    if root not in path.parents and path != root:
        raise ValueError("invalid media path")
    return path


def write_bytes(media_dir: Path, rel_path: str, data: bytes) -> Path:
    path = resolve(media_dir, rel_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def delete_path(media_dir: Path, rel_path: str) -> None:
    try:
        path = resolve(media_dir, rel_path)
    except ValueError:
        return
    if path.is_file():
        path.unlink()


def delete_class_dir(media_dir: Path, class_id: str) -> None:
    try:
        folder = resolve(media_dir, class_id)
    except ValueError:
        return
    if folder.is_dir():
        for child in folder.iterdir():
            if child.is_file():
                child.unlink()
        try:
            folder.rmdir()
        except OSError:
            pass


# ------------------------------------------------------------------ stores


class StorageError(Exception):
    """The media store could not be reached or refused a request."""


def check_rel(rel_path: str) -> str:
    """Raise ValueError unless rel_path is a safe `<class>/<file>` name. Returns it unchanged."""
    resolve(Path("/nonexistent-root"), rel_path)
    return rel_path


class LocalMediaStore:
    kind = "local"

    def __init__(self, root: Path, scratch: Path):
        self.root = root
        self.scratch = scratch
        self.root.mkdir(parents=True, exist_ok=True)
        self.scratch.mkdir(parents=True, exist_ok=True)

    def scratch_file(self, suffix: str = "") -> Path:
        handle, name = tempfile.mkstemp(dir=self.scratch, suffix=suffix)
        os.close(handle)
        return Path(name)

    def put_file(self, rel_path: str, src: Path, mime: str) -> int:
        """Take the file at src into the store. The source is moved, not copied. Returns its size."""
        dest = resolve(self.root, rel_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = Path(src).stat().st_size
        shutil.move(str(src), str(dest))
        return size

    def put_bytes(self, rel_path: str, data: bytes, mime: str) -> None:
        write_bytes(self.root, rel_path, data)

    def get_bytes(self, rel_path: str) -> bytes:
        path = resolve(self.root, rel_path)
        if not path.is_file():
            raise FileNotFoundError(rel_path)
        return path.read_bytes()

    @contextmanager
    def local_copy(self, rel_path: str) -> Iterator[Path]:
        path = resolve(self.root, rel_path)
        if not path.is_file():
            raise FileNotFoundError(rel_path)
        yield path

    def delete(self, rel_path: str) -> None:
        delete_path(self.root, rel_path)

    def delete_class(self, class_id: str) -> None:
        delete_class_dir(self.root, class_id)

    def ensure_ready(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)


# Set by tests to route Supabase calls to an in-memory fake. Never set in production.
TEST_TRANSPORT: httpx.BaseTransport | None = None


class SupabaseMediaStore:
    """Supabase Storage over its REST API, with the service key. Private bucket.

    A file larger than part_bytes is stored as `<name>.p0000`, `<name>.p0001`, ... because the
    Free plan refuses objects above 50 MB. Reading puts them back together.
    """

    kind = "supabase"
    MAX_PARTS = 10_000

    def __init__(
        self, url: str, key: str, bucket: str, scratch: Path, part_bytes: int = 40 * 1024 * 1024,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base = url.rstrip("/") + "/storage/v1"
        self.bucket = bucket
        self.scratch = scratch
        self.part_bytes = max(1, int(part_bytes))
        self.scratch.mkdir(parents=True, exist_ok=True)
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {key}", "apikey": key},
            timeout=httpx.Timeout(120.0, connect=15.0),
            transport=transport or TEST_TRANSPORT,
        )

    # -- helpers --
    def _object(self, name: str) -> str:
        """Upload address (POST). Reads use the authenticated address, which is the documented one for private buckets."""
        return f"{self.base}/object/{self.bucket}/{name}"

    def _read_url(self, name: str) -> str:
        return f"{self.base}/object/authenticated/{self.bucket}/{name}"

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            return self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise StorageError(f"The media store could not be reached ({type(exc).__name__}).") from exc

    @staticmethod
    def _fail(response: httpx.Response, what: str) -> StorageError:
        return StorageError(f"The media store refused to {what} (status {response.status_code}).")

    def _part_name(self, rel_path: str, index: int) -> str:
        return f"{rel_path}.p{index:04d}"

    def scratch_file(self, suffix: str = "") -> Path:
        handle, name = tempfile.mkstemp(dir=self.scratch, suffix=suffix)
        os.close(handle)
        return Path(name)

    def ensure_ready(self) -> None:
        """Make sure the bucket exists and is private. Creates it when missing."""
        found = self._send("GET", f"{self.base}/bucket/{self.bucket}")
        if found.status_code == 200:
            if found.json().get("public"):
                log.warning("media bucket %s is public; it should be private", self.bucket)
            return
        made = self._send("POST", f"{self.base}/bucket", json={"id": self.bucket, "name": self.bucket, "public": False})
        if made.status_code not in (200, 201, 409):
            raise self._fail(made, "create the media bucket")

    # -- writes --
    def _put_object(self, name: str, data: bytes, mime: str) -> None:
        response = self._send(
            "POST", self._object(name), content=data, headers={"Content-Type": mime or "application/octet-stream", "x-upsert": "true"}
        )
        if response.status_code not in (200, 201):
            raise self._fail(response, "store a file")

    def put_bytes(self, rel_path: str, data: bytes, mime: str) -> None:
        check_rel(rel_path)
        if len(data) <= self.part_bytes:
            self._put_object(rel_path, data, mime)
            return
        self._put_parts(rel_path, [data[i:i + self.part_bytes] for i in range(0, len(data), self.part_bytes)], mime)

    def _put_parts(self, rel_path: str, pieces, mime: str) -> None:
        written = []
        try:
            for index, piece in enumerate(pieces):
                if index >= self.MAX_PARTS:
                    raise StorageError("The file is too large for the media store.")
                name = self._part_name(rel_path, index)
                self._put_object(name, piece, mime)
                written.append(name)
        except BaseException:
            self._remove_names(written)
            raise

    def put_file(self, rel_path: str, src: Path, mime: str) -> int:
        """Upload the file at src, then remove the local copy. Returns its size."""
        check_rel(rel_path)
        src = Path(src)
        size = src.stat().st_size
        if size <= self.part_bytes:
            self._put_object(rel_path, src.read_bytes(), mime)
        else:
            def pieces():
                with src.open("rb") as handle:
                    while True:
                        chunk = handle.read(self.part_bytes)
                        if not chunk:
                            return
                        yield chunk

            self._put_parts(rel_path, pieces(), mime)
        src.unlink(missing_ok=True)
        return size

    # -- reads --
    def get_bytes(self, rel_path: str) -> bytes:
        check_rel(rel_path)
        response = self._send("GET", self._read_url(rel_path))
        if response.status_code == 200:
            return response.content
        if response.status_code not in (400, 404):
            raise self._fail(response, "read a file")
        out = bytearray()
        for index in range(self.MAX_PARTS):
            part = self._send("GET", self._read_url(self._part_name(rel_path, index)))
            if part.status_code in (400, 404):
                break
            if part.status_code != 200:
                raise self._fail(part, "read a file")
            out += part.content
        if not out:
            raise FileNotFoundError(rel_path)
        return bytes(out)

    def _download_to(self, name: str, handle) -> bool:
        try:
            with self._client.stream("GET", self._read_url(name)) as response:
                if response.status_code in (400, 404):
                    return False
                if response.status_code != 200:
                    raise self._fail(response, "read a file")
                for chunk in response.iter_bytes(256 * 1024):
                    handle.write(chunk)
                return True
        except httpx.HTTPError as exc:
            raise StorageError(f"The media store could not be reached ({type(exc).__name__}).") from exc

    @contextmanager
    def local_copy(self, rel_path: str) -> Iterator[Path]:
        """A temporary local file with the content, for tools that need a path (ffmpeg, zip)."""
        check_rel(rel_path)
        path = self.scratch_file(Path(rel_path).suffix)
        try:
            with path.open("wb") as handle:
                found = self._download_to(rel_path, handle)
                if not found:
                    for index in range(self.MAX_PARTS):
                        if not self._download_to(self._part_name(rel_path, index), handle):
                            break
                        found = True
            if not found:
                raise FileNotFoundError(rel_path)
            yield path
        finally:
            path.unlink(missing_ok=True)

    # -- deletes --
    def _remove_names(self, names: list[str]) -> None:
        if not names:
            return
        try:
            response = self._client.request("DELETE", f"{self.base}/object/{self.bucket}", json={"prefixes": names})
            if response.status_code not in (200, 204):
                log.warning("media delete returned %s", response.status_code)
        except httpx.HTTPError as exc:
            log.warning("media delete failed (%s)", type(exc).__name__)

    def _list(self, prefix: str, search: str | None = None) -> list[str]:
        names: list[str] = []
        offset = 0
        while True:
            body = {"prefix": prefix, "limit": 1000, "offset": offset}
            if search:
                body["search"] = search
            response = self._send("POST", f"{self.base}/object/list/{self.bucket}", json=body)
            if response.status_code != 200:
                raise self._fail(response, "list files")
            page = response.json()
            names += [item["name"] for item in page if item.get("id") is not None or item.get("metadata") is not None]
            if len(page) < 1000:
                return names
            offset += 1000

    def delete(self, rel_path: str) -> None:
        try:
            check_rel(rel_path)
        except ValueError:
            return
        class_id, _, file_name = rel_path.partition("/")
        found = [rel_path]
        try:
            found += [f"{class_id}/{n}" for n in self._list(class_id, file_name) if n.startswith(file_name + ".p")]
        except StorageError as exc:
            log.warning("could not list parts of a media file: %s", exc)
        self._remove_names(found)

    def delete_class(self, class_id: str) -> None:
        try:
            resolve(Path("/nonexistent-root"), class_id)
            names = [f"{class_id}/{n}" for n in self._list(class_id)]
        except (ValueError, StorageError) as exc:
            log.warning("could not clear a class folder: %s", exc)
            return
        for i in range(0, len(names), 100):
            self._remove_names(names[i:i + 100])


def build_media_store(settings, transport: httpx.BaseTransport | None = None):
    scratch = settings.data_dir / "tmp" / "work"
    if settings.supabase_url:
        return SupabaseMediaStore(
            settings.supabase_url, settings.supabase_service_key, settings.supabase_bucket, scratch,
            part_bytes=settings.storage_part_bytes, transport=transport,
        )
    return LocalMediaStore(settings.media_dir, scratch)
