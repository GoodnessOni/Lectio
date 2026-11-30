"""Replacing or cancelling the class invitation: the old link stops, members stay in."""

import pytest

from tests.conftest import create_class_full, join, member_headers
from tests.test_roles import _lesson, _setup


def class_as(client, headers, class_id):
    return client.get(f"/v1/classes/{class_id}", headers=headers)


def test_replacing_the_link_stops_the_old_one_and_keeps_members(strict_client):
    client = strict_client
    team = _setup(client)
    cid, old = team["class"]["id"], team["class"]["inviteToken"]
    assert join(client, old, "Early").status_code == 200

    rotated = client.post(f"/v1/classes/{cid}/invite/rotate", headers=team["editor"])
    assert rotated.status_code == 200, rotated.text
    new = rotated.json()["class"]
    assert new["inviteToken"].startswith("tok_") and new["inviteToken"] != old
    assert new["inviteActive"] is True and new["inviteChangedBy"] == "Editor" and new["inviteChangedAt"]

    # The old link can no longer join, and no longer opens the class by itself.
    refused = join(client, old, "Latecomer")
    assert refused.status_code == 401 and "not valid any more" in refused.json()["error"]["message"]
    assert client.get(f"/v1/classes/{cid}", headers={"X-Invite-Token": old}).status_code == 401
    # The new link works.
    assert join(client, new["inviteToken"], "Latecomer").status_code == 200
    assert client.get(f"/v1/classes/{cid}", headers={"X-Invite-Token": new["inviteToken"]}).status_code == 200
    # Everyone who was already in keeps their own access and role.
    for who, role in (("owner", "owner"), ("editor", "editor"), ("member", "member")):
        seen = class_as(client, team[who], cid)
        assert seen.status_code == 200 and seen.json()["me"]["role"] == role
    lesson = _lesson(client, team["member"], cid)
    assert lesson.status_code == 201


def test_members_never_see_the_invitation_or_its_state(strict_client):
    client = strict_client
    team = _setup(client)
    cid = team["class"]["id"]
    as_member = class_as(client, team["member"], cid).json()["class"]
    assert as_member["inviteToken"] is None and as_member["inviteActive"] is None and as_member["inviteChangedBy"] is None
    as_editor = class_as(client, team["editor"], cid).json()["class"]
    assert as_editor["inviteToken"] and as_editor["inviteActive"] is True and as_editor["inviteChangedAt"] is None


def test_only_editors_and_the_owner_may_change_the_invitation(strict_client):
    client = strict_client
    team = _setup(client)
    cid = team["class"]["id"]
    for verb, url in (("post", f"/v1/classes/{cid}/invite/rotate"), ("delete", f"/v1/classes/{cid}/invite")):
        refused = getattr(client, verb)(url, headers=team["member"])
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "forbidden"
        assert refused.json()["error"]["details"]["requiredRole"] == "editor"
    # An invitation on its own is a member, so it cannot replace itself either.
    token = team["class"]["inviteToken"]
    assert client.post(f"/v1/classes/{cid}/invite/rotate", headers={"X-Invite-Token": token}).status_code == 403
    assert class_as(client, team["editor"], cid).json()["class"]["inviteToken"] == token
    assert client.post(f"/v1/classes/{cid}/invite/rotate", headers=team["owner"]).status_code == 200


def test_cancelling_turns_invitations_off_until_a_new_link_is_made(strict_client):
    client = strict_client
    team = _setup(client)
    cid, old = team["class"]["id"], team["class"]["inviteToken"]
    cancelled = client.delete(f"/v1/classes/{cid}/invite", headers=team["owner"])
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()["class"]
    assert body["inviteActive"] is False and body["inviteToken"] is None and body["inviteChangedBy"] == "Owner"
    assert join(client, old, "Nobody").status_code == 401
    seen = class_as(client, team["editor"], cid).json()["class"]
    assert seen["inviteActive"] is False and seen["inviteToken"] is None
    # Cancelling twice is harmless, and members are untouched.
    assert client.delete(f"/v1/classes/{cid}/invite", headers=team["editor"]).status_code == 200
    assert class_as(client, team["member"], cid).status_code == 200
    # A new link turns invitations back on, and it is not the old one.
    back = client.post(f"/v1/classes/{cid}/invite/rotate", headers=team["editor"]).json()["class"]
    assert back["inviteActive"] is True and back["inviteToken"] != old
    assert join(client, old, "Nobody").status_code == 401
    assert join(client, back["inviteToken"], "Newcomer").status_code == 200


def test_every_link_ever_made_stays_dead(strict_client):
    client = strict_client
    team = _setup(client)
    cid = team["class"]["id"]
    seen = [team["class"]["inviteToken"]]
    for _ in range(3):
        seen.append(client.post(f"/v1/classes/{cid}/invite/rotate", headers=team["editor"]).json()["class"]["inviteToken"])
    assert len(set(seen)) == 4
    for dead in seen[:-1]:
        assert join(client, dead, "Late").status_code == 401
    assert join(client, seen[-1], "Fine").status_code == 200


def test_a_member_who_rejoins_keeps_their_name_claim(strict_client):
    client = strict_client
    team = _setup(client)
    cid = team["class"]["id"]
    new = client.post(f"/v1/classes/{cid}/invite/rotate", headers=team["editor"]).json()["class"]["inviteToken"]
    again = join(client, new, "Member")
    assert again.status_code == 409 and again.json()["error"]["code"] == "name_taken"


def test_another_class_cannot_touch_this_invitation(strict_client):
    client = strict_client
    one, two = _setup(client), _setup(client)
    cid = one["class"]["id"]
    assert client.post(f"/v1/classes/{cid}/invite/rotate", headers=two["owner"]).status_code == 404
    assert client.delete(f"/v1/classes/{cid}/invite", headers=two["owner"]).status_code == 404
    assert join(client, one["class"]["inviteToken"], "Still fine").status_code == 200


@pytest.mark.sqlite_only
def test_existing_classes_stay_open_after_the_migration(strict_client):
    client = strict_client
    created = create_class_full(client, "Owner")
    db = client.app.state.db
    cols = {r["name"]: r for r in db.execute("PRAGMA table_info(classes)").fetchall()}
    assert {"invite_active", "invite_changed_at", "invite_changed_by"} <= set(cols)
    assert cols["invite_active"]["dflt_value"] == "1"
    row = db.execute("SELECT invite_active FROM classes WHERE id = ?", (created["class"]["id"],)).fetchone()
    assert row["invite_active"] == 1


def test_browsers_may_send_delete_for_the_invitation(strict_client):
    client = strict_client
    response = client.options(
        "/v1/classes/cls_x/invite",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "DELETE", "Access-Control-Request-Headers": "x-member-token"},
    )
    assert response.status_code == 200 and "DELETE" in response.headers["access-control-allow-methods"]
