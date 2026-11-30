"""A small in-memory sliding-window limiter for abuse control.

It lives in the memory of one service process, which fits the single instance the free plan runs.
A second instance would count separately. A shared counter in the database is planned for that day.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

from starlette.requests import Request


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, max_keys: int = 20_000):
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def hit(self, key: str, limit: int, window_sec: float) -> int | None:
        """Count one attempt. Returns None when allowed, or the seconds to wait when over the limit."""
        now = self._clock()
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] >= window_sec:
                bucket.popleft()
            if len(bucket) >= limit:
                return max(1, int(window_sec - (now - bucket[0])) + 1)
            bucket.append(now)
            if len(self._hits) > self._max_keys:
                self._prune(now, window_sec)
            return None

    def _prune(self, now: float, window_sec: float) -> None:
        for name in [k for k, b in self._hits.items() if not b or now - b[-1] >= window_sec]:
            del self._hits[name]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def client_ip(request: Request, proxy_hops: int) -> str:
    """The caller's address. With proxy_hops trusted proxies, the entry they appended is used.

    Entries a client writes itself sit at the front of X-Forwarded-For, so they are never trusted.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    parts = [p.strip() for p in forwarded.split(",") if p.strip()]
    if proxy_hops > 0 and parts:
        return parts[-proxy_hops] if len(parts) >= proxy_hops else parts[0]
    return request.client.host if request.client else "unknown"
