"""An in-memory stand-in for the Supabase Storage REST API, used through httpx.MockTransport."""

from __future__ import annotations

import json
from urllib.parse import unquote, urlparse

import httpx


class FakeSupabaseStorage:
    def __init__(self, key: str = "test-service-key", object_limit: int = 50 * 1024 * 1024):
        self.key = key
        self.object_limit = object_limit
        self.buckets: dict[str, bool] = {}
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.requests: list[tuple[str, str]] = []
        self.fail_with: int | None = None
        self.users: dict[str, dict] = {}
        self.auth_calls = 0
        self.transport = httpx.MockTransport(self._handle)

    # -- helpers for tests --
    def sign_in(self, sub: str, email: str | None = None, provider: str = "google", name: str | None = None) -> str:
        """A sign-in the fake Auth service will accept. Returns the access token to send as a bearer."""
        token = f"jwt-{sub}-{len(self.users)}"
        self.users[token] = {
            "id": sub, "email": email or f"{sub}@example.com",
            "app_metadata": {"provider": provider},
            "user_metadata": {"full_name": name or sub.title()},
        }
        return token

    def expire(self, token: str) -> None:
        self.users.pop(token, None)

    def names(self, bucket: str = "lectio-media") -> list[str]:
        return sorted(name for (b, name) in self.objects if b == bucket)

    def _reply(self, status: int, body=None) -> httpx.Response:
        return httpx.Response(status, json=body if body is not None else {})

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = unquote(urlparse(str(request.url)).path)
        self.requests.append((request.method, path))
        if self.fail_with:
            return self._reply(self.fail_with, {"message": "forced failure"})
        if path == "/auth/v1/user":
            if request.headers.get("apikey") != self.key:
                return self._reply(401, {"message": "bad key"})
            self.auth_calls += 1
            user = self.users.get(request.headers.get("authorization", "")[len("Bearer "):])
            return self._reply(200, user) if user else self._reply(401, {"message": "invalid JWT"})
        if request.headers.get("authorization") != f"Bearer {self.key}" or request.headers.get("apikey") != self.key:
            return self._reply(401, {"message": "bad key"})
        assert path.startswith("/storage/v1/"), path
        rest = path[len("/storage/v1/"):]
        if rest == "bucket" and request.method == "POST":
            body = json.loads(request.content)
            if body["id"] in self.buckets:
                return self._reply(409, {"message": "exists"})
            self.buckets[body["id"]] = bool(body.get("public"))
            return self._reply(200, {"name": body["id"]})
        if rest.startswith("bucket/") and request.method == "GET":
            bucket = rest[len("bucket/"):]
            if bucket not in self.buckets:
                return self._reply(404, {"message": "Bucket not found"})
            return self._reply(200, {"id": bucket, "public": self.buckets[bucket]})
        if rest.startswith("object/list/") and request.method == "POST":
            bucket = rest[len("object/list/"):]
            body = json.loads(request.content)
            prefix = body.get("prefix", "").strip("/")
            search = body.get("search") or ""
            items = []
            for (b, name), (data, mime) in sorted(self.objects.items()):
                if b != bucket or not name.startswith(prefix + "/"):
                    continue
                leaf = name[len(prefix) + 1:]
                if "/" in leaf or search not in leaf:
                    continue
                items.append({"name": leaf, "id": "x", "metadata": {"size": len(data), "mimetype": mime}})
            offset, limit = body.get("offset", 0), body.get("limit", 100)
            return self._reply(200, items[offset:offset + limit])
        if rest.startswith("object/"):
            tail = rest[len("object/"):]
            authenticated = tail.startswith("authenticated/")
            if authenticated:
                tail = tail[len("authenticated/"):]
            bucket, _, name = tail.partition("/")
            if request.method == "GET" and not authenticated:
                return self._reply(400, {"message": "private buckets are read through the authenticated address"})
            if bucket not in self.buckets:
                return self._reply(404, {"message": "Bucket not found"})
            if request.method == "DELETE" and not name:
                for prefix in json.loads(request.content)["prefixes"]:
                    self.objects.pop((bucket, prefix), None)
                return self._reply(200, [])
            if request.method == "POST":
                if len(request.content) > self.object_limit:
                    return self._reply(413, {"message": "The object exceeded the maximum allowed size"})
                self.objects[(bucket, name)] = (request.content, request.headers.get("content-type", ""))
                return self._reply(200, {"Key": f"{bucket}/{name}"})
            if request.method == "GET":
                found = self.objects.get((bucket, name))
                if found is None:
                    return self._reply(404, {"statusCode": "404", "error": "not_found"})
                return httpx.Response(200, content=found[0], headers={"content-type": found[1] or "application/octet-stream"})
        return self._reply(400, {"message": f"unhandled {request.method} {rest}"})
