"""Accounts, devices, member linking and progress.

Accounts are optional. Joining a class by its link makes a plain member and never asks for a
sign-in. An account only adds three things: restoring memberships and progress on a new phone,
a cap on how many phones share one account, and the proof of identity that privileged roles need.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from .db import Database
from .errors import AppError
from .ids import new_id, new_member_token, utc_now
from .store import ROLE_RANK, member_by_name

# Roles that must be tied to a signed-in account. member is not here: anyone can join without one.
# lecturer, admin and premium are planned: they cannot be granted yet, and the day they can,
# the same rule already covers them.
ACCOUNT_REQUIRED_ROLES = frozenset({"owner", "editor", "lecturer", "admin", "premium"})

PROGRESS_KINDS = ("quiz", "study", "note")
PROGRESS_MAX_ENTRIES = 400
PROGRESS_MAX_VALUE_BYTES = 8 * 1024


def role_needs_account(role: str) -> bool:
    return role in ACCOUNT_REQUIRED_ROLES


class DeviceLimit(Exception):
    def __init__(self, devices: list[dict], limit: int):
        self.devices = devices
        self.limit = limit
        super().__init__("device limit reached")


def _iso_after(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def due_in(days: int) -> str:
    return _iso_after(days)


# ---- accounts and devices

def upsert_account(db: Database, auth_user_id: str, email: str | None, name: str | None) -> dict:
    now = utc_now()
    row = db.execute("SELECT * FROM accounts WHERE auth_user_id = ?", (auth_user_id,)).fetchone()
    if row is None:
        account_id = new_id("acc")
        db.execute(
            "INSERT INTO accounts(id, auth_user_id, email, name, created_at, last_login_at) VALUES (?,?,?,?,?,?)",
            (account_id, auth_user_id, email, name, now, now),
        )
    else:
        account_id = row["id"]
        db.execute(
            "UPDATE accounts SET email = ?, name = ?, last_login_at = ? WHERE id = ?",
            (email or row["email"], name or row["name"], now, account_id),
        )
    return dict(db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone())


def account_by_id(db: Database, account_id: str) -> dict | None:
    row = db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    return dict(row) if row else None


def devices_for_account(db: Database, account_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM devices WHERE account_id = ? AND revoked_at IS NULL ORDER BY created_at ASC, id ASC",
        (account_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def serialize_device(device: dict, current_key: str | None = None) -> dict:
    return {
        "id": device["id"],
        "label": device.get("label") or "A device",
        "addedAt": device["created_at"],
        "lastSeenAt": device["last_seen_at"],
        "current": bool(current_key) and device["device_key"] == current_key,
    }


def register_device(db: Database, account_id: str, device_key: str, label: str | None, cap: int) -> dict:
    """Make this device one of the account's devices. Raises DeviceLimit when the cap is reached."""
    now = utc_now()
    row = db.execute(
        "SELECT * FROM devices WHERE account_id = ? AND device_key = ?", (account_id, device_key)
    ).fetchone()
    active = devices_for_account(db, account_id)
    if row is not None and row["revoked_at"] is None:
        db.execute("UPDATE devices SET last_seen_at = ?, label = ? WHERE id = ?", (now, label or row["label"], row["id"]))
        return dict(db.execute("SELECT * FROM devices WHERE id = ?", (row["id"],)).fetchone())
    if len(active) >= cap:
        raise DeviceLimit(active, cap)
    if row is not None:
        db.execute(
            "UPDATE devices SET revoked_at = NULL, last_seen_at = ?, label = ? WHERE id = ?",
            (now, label or row["label"], row["id"]),
        )
        device_id = row["id"]
    else:
        device_id = new_id("dev")
        db.execute(
            "INSERT INTO devices(id, account_id, device_key, label, created_at, last_seen_at) VALUES (?,?,?,?,?,?)",
            (device_id, account_id, device_key, label, now, now),
        )
    return dict(db.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone())


def revoke_device(db: Database, account_id: str, device_id: str) -> bool:
    """Cut a device off. Its tokens stop working; the member's original token is replaced."""
    device = db.execute(
        "SELECT * FROM devices WHERE id = ? AND account_id = ? AND revoked_at IS NULL", (device_id, account_id)
    ).fetchone()
    if device is None:
        return False
    for held in db.execute("SELECT * FROM device_tokens WHERE device_id = ?", (device_id,)).fetchall():
        db.execute(
            "UPDATE members SET member_token = ? WHERE class_id = ? AND display_name = ? AND member_token = ?",
            (new_member_token(), held["class_id"], held["display_name"], held["token"]),
        )
    db.execute("DELETE FROM device_tokens WHERE device_id = ?", (device_id,))
    db.execute("UPDATE devices SET revoked_at = ? WHERE id = ?", (utc_now(), device_id))
    return True


def device_token_for(db: Database, device_id: str, class_id: str, display_name: str) -> str:
    """A member token for this device and member. The same one is reused on later restores."""
    row = db.execute(
        "SELECT token FROM device_tokens WHERE device_id = ? AND class_id = ? AND display_name = ?",
        (device_id, class_id, display_name),
    ).fetchone()
    if row is not None:
        return row["token"]
    token = new_member_token()
    db.execute(
        "INSERT INTO device_tokens(token, device_id, class_id, display_name, created_at) VALUES (?,?,?,?,?)",
        (token, device_id, class_id, display_name, utc_now()),
    )
    return token


def memberships(db: Database, account_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT m.class_id AS class_id, m.display_name AS display_name, m.role AS role, "
        "c.title AS class_name, c.level AS level, c.department AS department, c.session AS session "
        "FROM members m JOIN classes c ON c.id = m.class_id "
        "WHERE m.account_id = ? AND m.merged_into IS NULL ORDER BY m.linked_at ASC, m.created_at ASC",
        (account_id,),
    ).fetchall()
    return [dict(r) for r in rows]


# ---- linking and merging

def _merge_progress(db: Database, class_id: str, source: str, target: str) -> None:
    for row in db.execute(
        "SELECT * FROM member_progress WHERE class_id = ? AND display_name = ?", (class_id, source)
    ).fetchall():
        mine = db.execute(
            "SELECT updated_at FROM member_progress WHERE class_id = ? AND display_name = ? AND kind = ? AND item_key = ?",
            (class_id, target, row["kind"], row["item_key"]),
        ).fetchone()
        if mine is None or mine["updated_at"] < row["updated_at"]:
            db.execute(
                "INSERT INTO member_progress(class_id, display_name, kind, item_key, value_json, updated_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT (class_id, display_name, kind, item_key) "
                "DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                (class_id, target, row["kind"], row["item_key"], row["value_json"], row["updated_at"]),
            )
    db.execute("DELETE FROM member_progress WHERE class_id = ? AND display_name = ?", (class_id, source))


def link_member(db: Database, member: dict, account: dict, device: dict) -> dict:
    """Tie the device's member to the account and return the member the account keeps in that class.

    The account holds at most one live member per class. When it already has one, the device's
    member is merged into it: progress is combined (the newer entry of each item wins), the higher
    role is kept, and the device's member stays only as a pointer so its token keeps working.
    """
    class_id = member["class_id"]
    if member.get("account_id") and member["account_id"] != account["id"]:
        raise AppError(
            409, "member_linked",
            "This place in the class already belongs to another account. Ask the class owner for help.",
        )
    now = utc_now()
    existing = db.execute(
        "SELECT * FROM members WHERE account_id = ? AND class_id = ? AND merged_into IS NULL",
        (account["id"], class_id),
    ).fetchone()
    existing = dict(existing) if existing else None
    if existing is None:
        db.execute(
            "UPDATE members SET account_id = ?, linked_at = ?, signin_due_at = NULL "
            "WHERE class_id = ? AND display_name = ?",
            (account["id"], now, class_id, member["display_name"]),
        )
        canonical = member_by_name(db, class_id, member["display_name"])
    elif existing["display_name"] == member["display_name"]:
        canonical = existing
    else:
        keep = existing
        higher = member["role"] if ROLE_RANK[member["role"]] > ROLE_RANK[keep["role"]] else keep["role"]
        _merge_progress(db, class_id, member["display_name"], keep["display_name"])
        db.execute(
            "UPDATE members SET role = ?, signin_due_at = NULL WHERE class_id = ? AND display_name = ?",
            (higher, class_id, keep["display_name"]),
        )
        db.execute(
            "UPDATE members SET account_id = ?, linked_at = ?, merged_into = ?, role = 'member', signin_due_at = NULL "
            "WHERE class_id = ? AND display_name = ?",
            (account["id"], now, keep["display_name"], class_id, member["display_name"]),
        )
        canonical = member_by_name(db, class_id, keep["display_name"])
    if member.get("member_token"):
        db.execute(
            "INSERT INTO device_tokens(token, device_id, class_id, display_name, created_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT (token) DO NOTHING",
            (member["member_token"], device["id"], class_id, member["display_name"], now),
        )
    return canonical  # type: ignore[return-value]


def set_signin_due(db: Database, class_id: str, display_name: str, due: str | None) -> None:
    db.execute(
        "UPDATE members SET signin_due_at = ? WHERE class_id = ? AND display_name = ?",
        (due, class_id, display_name),
    )


# ---- progress

def progress_list(db: Database, class_id: str, display_name: str) -> list[dict]:
    rows = db.execute(
        "SELECT kind, item_key, value_json, updated_at FROM member_progress "
        "WHERE class_id = ? AND display_name = ? ORDER BY updated_at ASC, item_key ASC",
        (class_id, display_name),
    ).fetchall()
    return [
        {"kind": r["kind"], "key": r["item_key"], "value": json.loads(r["value_json"]), "updatedAt": r["updated_at"]}
        for r in rows
    ]


def progress_count(db: Database, class_id: str, display_name: str) -> int:
    row = db.execute(
        "SELECT COUNT(*) AS n FROM member_progress WHERE class_id = ? AND display_name = ?", (class_id, display_name)
    ).fetchone()
    return int(row["n"])


def progress_put(db: Database, class_id: str, display_name: str, kind: str, key: str, value) -> dict:
    encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if len(encoded.encode("utf-8")) > PROGRESS_MAX_VALUE_BYTES:
        raise AppError(400, "invalid_request", "That progress entry is too large.")
    has = db.execute(
        "SELECT 1 AS x FROM member_progress WHERE class_id = ? AND display_name = ? AND kind = ? AND item_key = ?",
        (class_id, display_name, kind, key),
    ).fetchone()
    if has is None and progress_count(db, class_id, display_name) >= PROGRESS_MAX_ENTRIES:
        raise AppError(400, "too_many_entries", "There is no room for more saved progress in this class.")
    now = utc_now()
    db.execute(
        "INSERT INTO member_progress(class_id, display_name, kind, item_key, value_json, updated_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT (class_id, display_name, kind, item_key) "
        "DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (class_id, display_name, kind, key, encoded, now),
    )
    return {"kind": kind, "key": key, "value": value, "updatedAt": now}


def progress_delete(db: Database, class_id: str, display_name: str, kind: str, key: str) -> None:
    db.execute(
        "DELETE FROM member_progress WHERE class_id = ? AND display_name = ? AND kind = ? AND item_key = ?",
        (class_id, display_name, kind, key),
    )
