"""Check a Supabase Auth sign-in (Google). Used only to prove who someone is.

The web page sends the short-lived access token it got from Supabase to this service once.
This service asks Supabase who the token belongs to, then forgets the token. Everything after
that uses the member tokens Lectio itself issues, so no Supabase session is kept on a device.
"""

from __future__ import annotations

import httpx

# Set by tests to route calls to an in-memory fake. Never set in production.
TEST_TRANSPORT: httpx.BaseTransport | None = None

# Only these sign-in methods count as proof of identity. Phone one-time codes are planned.
ACCEPTED_PROVIDERS = {"google"}


class AuthError(Exception):
    """The sign-in is not valid (expired, forged, or from a method that is not accepted)."""


class AuthUnavailable(Exception):
    """Supabase could not be reached or answered with a server error."""


class SupabaseAuth:
    def __init__(self, url: str, key: str, transport: httpx.BaseTransport | None = None):
        self._url = url.rstrip("/") + "/auth/v1/user"
        self._key = key
        self._client = httpx.Client(timeout=httpx.Timeout(15.0, connect=8.0), transport=transport or TEST_TRANSPORT)

    def verify(self, access_token: str) -> dict:
        """Return {sub, email, name, provider} for a valid token, or raise AuthError or AuthUnavailable."""
        token = (access_token or "").strip()
        if not token or len(token) > 4096:
            raise AuthError("Missing sign-in.")
        try:
            response = self._client.get(
                self._url, headers={"Authorization": f"Bearer {token}", "apikey": self._key}
            )
        except httpx.HTTPError as exc:
            raise AuthUnavailable(f"Sign-in could not be checked ({type(exc).__name__}).") from exc
        if response.status_code in (400, 401, 403):
            raise AuthError("This sign-in is not valid or has expired.")
        if response.status_code != 200:
            raise AuthUnavailable(f"Sign-in could not be checked (status {response.status_code}).")
        try:
            user = response.json()
        except ValueError as exc:
            raise AuthUnavailable("Sign-in could not be checked.") from exc
        sub = str(user.get("id") or "").strip()
        meta = user.get("app_metadata") or {}
        provider = str(meta.get("provider") or "").lower()
        if not sub or provider not in ACCEPTED_PROVIDERS:
            raise AuthError("This sign-in method is not accepted.")
        profile = user.get("user_metadata") or {}
        name = str(profile.get("full_name") or profile.get("name") or "").strip()[:120] or None
        email = str(user.get("email") or "").strip()[:200] or None
        return {"sub": sub, "email": email, "name": name, "provider": provider}
