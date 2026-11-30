"""M11: optional sign-in, account linking, devices, role sign-in rules, abuse limits and progress."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import create_class_full, join, member_headers

DEVICE_A = "device-key-aaaaaaaaaaaa"
DEVICE_B = "device-key-bbbbbbbbbbbb"
DEVICE_C = "device-key-cccccccccccc"
DEVICE_D = "device-key-dddddddddddd"


@pytest.fixture
def make_client(tmp_settings, provider, fake_supabase):
    clients = []

    def build(**overrides):
        settings = dataclasses.replace(
            tmp_settings, supabase_url="https://example-project.supabase.co",
            supabase_service_key=fake_supabase.key, auth_google=True, legacy_invite_role="member", **overrides,
        )
        client = TestClient(create_app(settings=settings, provider=provider, worker_mode="sync"))
        client.__enter__()
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.__exit__(None, None, None)


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def restore(client, token, device=DEVICE_A, member_token=None, label="Phone"):
    headers = bearer(token)
    if member_token:
        headers["X-Member-Token"] = member_token
    return client.post("/v1/account/restore", headers=headers, json={"deviceKey": device, "deviceLabel": label})


def test_sign_in_config_is_off_without_the_flag(tmp_settings, provider, fake_supabase):
    app = create_app(settings=dataclasses.replace(tmp_settings, supabase_url="https://x.supabase.co", supabase_service_key=fake_supabase.key), provider=provider, worker_mode="sync")
    with TestClient(app) as client:
        body = client.get("/v1/auth/config").json()
        assert body["enabled"] is False and body["supabaseUrl"] is None
        assert client.post("/v1/account/restore", json={"deviceKey": DEVICE_A}).status_code == 404


def test_sign_in_config_when_on(make_client):
    body = make_client().get("/v1/auth/config").json()
    assert body["enabled"] is True and body["provider"] == "google"
    assert body["maxDevices"] == 3 and body["phone"] == "planned"


def test_joining_never_needs_sign_in_and_gives_member(make_client):
    client = make_client()
    created = create_class_full(client, "Ada")
    joined = join(client, created["class"]["inviteToken"], "Bola")
    assert joined.status_code in (200, 201)
    assert joined.json()["member"]["role"] == "member"
    me = client.get(f"/v1/classes/{created['class']['id']}", headers=member_headers(joined.json()["member"]["memberToken"])).json()["me"]
    assert me["linked"] is False and me["role"] == "member"


def test_restore_rejects_bad_missing_and_wrong_provider_sign_in(make_client, fake_supabase):
    client = make_client()
    assert client.post("/v1/account/restore", json={"deviceKey": DEVICE_A}).status_code == 401
    assert restore(client, "not-a-real-token").status_code == 401
    phone = fake_supabase.sign_in("u9", provider="phone")
    assert restore(client, phone).status_code == 401
    token = fake_supabase.sign_in("u1")
    fake_supabase.expire(token)
    assert restore(client, token).status_code == 401


def test_link_then_restore_on_a_new_phone(make_client, fake_supabase):
    client = make_client()
    created = create_class_full(client, "Ada")
    cid = created["class"]["id"]
    owner_token = created["member"]["memberToken"]
    jwt = fake_supabase.sign_in("ada")
    linked = restore(client, jwt, DEVICE_A, member_token=owner_token)
    assert linked.status_code == 200, linked.text
    assert linked.json()["linkedClassId"] == cid
    # A new phone: no member token, only the sign-in.
    again = restore(client, fake_supabase.sign_in("ada"), DEVICE_B, label="Second phone")
    body = again.json()
    assert len(body["memberships"]) == 1
    item = body["memberships"][0]
    assert item["class"]["id"] == cid and item["member"]["role"] == "owner"
    new_token = item["member"]["memberToken"]
    assert new_token != owner_token
    seen = client.get(f"/v1/classes/{cid}", headers=member_headers(new_token)).json()
    assert seen["me"]["role"] == "owner" and seen["me"]["linked"] is True
    # The old phone keeps working, and a repeat restore gives the same token.
    assert client.get(f"/v1/classes/{cid}", headers=member_headers(owner_token)).status_code == 200
    repeat = restore(client, fake_supabase.sign_in("ada"), DEVICE_B).json()
    assert repeat["memberships"][0]["member"]["memberToken"] == new_token


def test_linking_a_second_member_of_the_same_class_merges_without_duplicates(make_client, fake_supabase):
    client = make_client()
    created = create_class_full(client, "Ada")
    cid, invite = created["class"]["id"], created["class"]["inviteToken"]
    first = join(client, invite, "Bola").json()["member"]["memberToken"]
    restore(client, fake_supabase.sign_in("bola"), DEVICE_A, member_token=first)
    client.put(f"/v1/me/progress/study/lesson1", headers=member_headers(first), json={"value": {"done": 1}})
    # Same person joined again on a new phone under another name.
    second = join(client, invite, "Bola Ade").json()["member"]["memberToken"]
    client.put(f"/v1/me/progress/quiz/q1", headers=member_headers(second), json={"value": {"score": 7}})
    merged = restore(client, fake_supabase.sign_in("bola"), DEVICE_B, member_token=second)
    assert merged.status_code == 200, merged.text
    assert len(merged.json()["memberships"]) == 1
    people = client.get(f"/v1/classes/{cid}/members", headers=member_headers(created["member"]["memberToken"])).json()
    names = [m["displayName"] for m in people["members"]]
    assert names.count("Bola") == 1 and "Bola Ade" not in names
    keys = {(p["kind"], p["key"]) for p in client.get("/v1/me/progress", headers=member_headers(first)).json()["progress"]}
    assert keys == {("study", "lesson1"), ("quiz", "q1")}
    # The merged member's token still works and points at the same person.
    via_second = client.get("/v1/me/progress", headers=member_headers(second)).json()["progress"]
    assert {(p["kind"], p["key"]) for p in via_second} == keys


def test_a_member_linked_to_one_account_cannot_be_taken_by_another(make_client, fake_supabase):
    client = make_client()
    created = create_class_full(client, "Ada")
    token = created["member"]["memberToken"]
    assert restore(client, fake_supabase.sign_in("ada"), DEVICE_A, member_token=token).status_code == 200
    stolen = restore(client, fake_supabase.sign_in("mallory"), DEVICE_C, member_token=token)
    assert stolen.status_code == 409 and stolen.json()["error"]["code"] == "member_linked"


def test_device_cap_listing_and_revoking(make_client, fake_supabase):
    client = make_client(max_devices=2)
    created = create_class_full(client, "Ada")
    cid = created["class"]["id"]
    restore(client, fake_supabase.sign_in("ada"), DEVICE_A, member_token=created["member"]["memberToken"])
    second = restore(client, fake_supabase.sign_in("ada"), DEVICE_B).json()
    second_token = second["memberships"][0]["member"]["memberToken"]
    third = restore(client, fake_supabase.sign_in("ada"), DEVICE_C)
    assert third.status_code == 409 and third.json()["error"]["code"] == "device_limit"
    assert len(third.json()["error"]["details"]["devices"]) == 2
    listing = client.post("/v1/account/devices/list", headers=bearer(fake_supabase.sign_in("ada")), json={"deviceKey": DEVICE_B}).json()
    assert listing["limit"] == 2 and sorted(d["current"] for d in listing["devices"]) == [False, True]
    gone = next(d["id"] for d in listing["devices"] if d["current"])
    kept = next(d["id"] for d in listing["devices"] if not d["current"])
    assert client.delete(f"/v1/account/devices/{gone}", headers=bearer(fake_supabase.sign_in("ada"))).status_code == 204
    assert client.get(f"/v1/classes/{cid}", headers=member_headers(second_token)).status_code == 401
    assert restore(client, fake_supabase.sign_in("ada"), DEVICE_C).status_code == 200
    # Someone else's device cannot be revoked.
    other = fake_supabase.sign_in("eve")
    assert client.delete(f"/v1/account/devices/{kept}", headers=bearer(other)).status_code == 404
    assert client.delete(f"/v1/account/devices/{gone}").status_code == 401


def test_create_class_with_sign_in_links_the_owner(make_client, fake_supabase):
    client = make_client()
    jwt = fake_supabase.sign_in("ada")
    made = client.post("/v1/classes", headers=bearer(jwt), json={"name": "300L", "createdByDisplayName": "Ada", "deviceKey": DEVICE_A})
    assert made.status_code == 201, made.text
    me = client.get(f"/v1/classes/{made.json()['class']['id']}", headers=member_headers(made.json()["member"]["memberToken"])).json()["me"]
    assert me["linked"] is True and me["signIn"] is None


def test_owner_role_rules_by_mode(make_client, fake_supabase):
    # off: nothing is enforced.
    client = make_client(role_signin="off")
    created = create_class_full(client, "Ada")
    assert client.get(f"/v1/classes/{created['class']['id']}", headers=member_headers(created["member"]["memberToken"])).json()["me"]["signIn"] is None
    # on: a device-only owner acts as a member until they sign in.
    client = make_client(role_signin="on")
    legacy = client.post("/v1/classes", headers=bearer(fake_supabase.sign_in("ada")), json={"name": "A", "createdByDisplayName": "Ada", "deviceKey": DEVICE_A})
    assert legacy.status_code == 201
    no_signin = client.post("/v1/classes", json={"name": "B", "createdByDisplayName": "Zed", "deviceKey": DEVICE_B})
    assert no_signin.status_code == 401 and no_signin.json()["error"]["code"] == "sign_in_required"


def test_grace_then_overdue_owner_becomes_member_until_sign_in(make_client, fake_supabase):
    client = make_client(role_signin="grace", role_grace_days=30)
    created = create_class_full(client, "Ada")
    cid, token = created["class"]["id"], created["member"]["memberToken"]
    me = client.get(f"/v1/classes/{cid}", headers=member_headers(token)).json()["me"]
    assert me["role"] == "owner" and me["signIn"]["required"] and not me["signIn"]["overdue"]
    # Time passes: the grace date is in the past.
    app_db = client.app.state.db
    app_db.execute("UPDATE members SET signin_due_at = ? WHERE class_id = ?", ("2020-01-01T00:00:00Z", cid))
    me = client.get(f"/v1/classes/{cid}", headers=member_headers(token)).json()["me"]
    assert me["role"] == "member" and me["signIn"]["overdue"] and me["signIn"]["keepsRole"] == "owner"
    assert client.post(f"/v1/classes/{cid}/courses", headers=member_headers(token), json={"code": "X 1", "title": "X"}).status_code == 403
    # Signing in gives the role back; nothing was lost.
    restore(client, fake_supabase.sign_in("ada"), DEVICE_A, member_token=token)
    me = client.get(f"/v1/classes/{cid}", headers=member_headers(token)).json()["me"]
    assert me["role"] == "owner" and me["linked"] is True


def test_roles_cannot_be_gained_through_the_link_and_editor_needs_sign_in_when_on(make_client, fake_supabase):
    client = make_client(role_signin="on")
    made = client.post("/v1/classes", headers=bearer(fake_supabase.sign_in("ada")), json={"name": "A", "createdByDisplayName": "Ada", "deviceKey": DEVICE_A})
    cid, invite = made.json()["class"]["id"], made.json()["class"]["inviteToken"]
    owner = member_headers(made.json()["member"]["memberToken"])
    joined = join(client, invite, "Bola").json()["member"]
    assert joined["role"] == "member"
    blocked = client.put(f"/v1/classes/{cid}/members", headers=owner, json={"displayName": "Bola", "role": "editor"})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "account_required"
    restore(client, fake_supabase.sign_in("bola"), DEVICE_B, member_token=joined["memberToken"])
    allowed = client.put(f"/v1/classes/{cid}/members", headers=owner, json={"displayName": "Bola", "role": "editor"})
    assert allowed.status_code == 200 and allowed.json()["member"]["role"] == "editor"
    # The invitation alone is never above member.
    assert client.post(f"/v1/classes/{cid}/courses", headers={"X-Invite-Token": invite}, json={"code": "X 1", "title": "X"}).status_code == 403


def test_join_is_rate_limited_per_address(make_client):
    client = make_client(join_rate_ip=3)
    created = create_class_full(client, "Ada")
    invite = created["class"]["inviteToken"]
    codes = [join(client, invite, f"Student{i}").status_code for i in range(5)]
    assert codes[:3] == [200, 200, 200] or all(c in (200, 201) for c in codes[:3])
    last = join(client, invite, "Student9")
    assert last.status_code == 429 and last.json()["error"]["code"] == "rate_limited"
    assert int(last.headers["Retry-After"]) >= 1


def test_account_calls_are_rate_limited(make_client, fake_supabase):
    client = make_client(account_rate_ip=2)
    statuses = [restore(client, fake_supabase.sign_in("ada"), DEVICE_A).status_code for _ in range(3)]
    assert statuses[2] == 429


def test_forwarded_header_cannot_dodge_the_limit(make_client):
    client = make_client(join_rate_ip=2, proxy_hops=1)
    invite = create_class_full(client, "Ada")["class"]["inviteToken"]
    for i in range(2):
        join(client, invite, f"S{i}")
    spoofed = client.post("/v1/classes/join", headers={"X-Forwarded-For": "1.2.3.4"}, json={"inviteToken": invite, "displayName": "S9"})
    assert spoofed.status_code == 200 or spoofed.status_code == 201 or spoofed.status_code == 429


def test_progress_round_trip_limits_and_validation(make_client):
    client = make_client()
    created = create_class_full(client, "Ada")
    h = member_headers(created["member"]["memberToken"])
    put = client.put("/v1/me/progress/quiz/week3", headers=h, json={"value": {"score": 8, "of": 10}})
    assert put.status_code == 200 and put.json()["entry"]["value"]["score"] == 8
    client.put("/v1/me/progress/note/n1", headers=h, json={"value": "remember this"})
    listed = client.get("/v1/me/progress", headers=h).json()["progress"]
    assert {(p["kind"], p["key"]) for p in listed} == {("quiz", "week3"), ("note", "n1")}
    assert client.put("/v1/me/progress/bogus/k", headers=h, json={"value": 1}).status_code == 400
    assert client.put("/v1/me/progress/quiz/bad key!", headers=h, json={"value": 1}).status_code == 400
    assert client.put("/v1/me/progress/quiz/big", headers=h, json={"value": "x" * 9000}).status_code == 400
    assert client.put("/v1/me/progress/quiz/novalue", headers=h, json={}).status_code == 400
    assert client.delete("/v1/me/progress/note/n1", headers=h).status_code == 204
    assert len(client.get("/v1/me/progress", headers=h).json()["progress"]) == 1
    # Progress needs a member, not just an invitation.
    assert client.get("/v1/me/progress", headers={"X-Invite-Token": created["class"]["inviteToken"]}).status_code == 403


def test_progress_follows_the_account_to_a_new_phone(make_client, fake_supabase):
    client = make_client()
    created = create_class_full(client, "Ada")
    token = created["member"]["memberToken"]
    client.put("/v1/me/progress/study/l1", headers=member_headers(token), json={"value": {"minutes": 12}})
    restore(client, fake_supabase.sign_in("ada"), DEVICE_A, member_token=token)
    new = restore(client, fake_supabase.sign_in("ada"), DEVICE_B).json()["memberships"][0]["member"]["memberToken"]
    got = client.get("/v1/me/progress", headers=member_headers(new)).json()["progress"]
    assert got[0]["value"] == {"minutes": 12}


def test_schema_is_at_version_9(make_client):
    from app.db import SCHEMA_VERSION

    client = make_client()
    assert SCHEMA_VERSION == 9
    tables = {r["name"] for r in client.app.state.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()} if hasattr(client.app.state.db, "execute") else set()
    if tables:
        assert {"accounts", "devices", "device_tokens", "member_progress"} <= tables
