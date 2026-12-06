"""Grant gate removal (task 6.1; Req 10.1~10.7, 11.2~11.3, 12.5).

Member service access depends only on a valid Session_Token, an active account and the per-action role.
Grant records, grant actions and a body `grantId` stay readable as deprecated compatibility, but they
are never consulted by member service access. All approved accounts share the same (quality) tier.
"""
import importlib
import json
import time
from types import SimpleNamespace

import pytest

import access_controller
import grant_service
from access_controller import RequestContext
from conftest import ACTING_USER_ID

MEMBER_SERVICE_ACTIONS = [
    "learn-style", "analyze-images", "generate-draft", "rebuild-from-stored", "run-research", "send-chat-turn",
]
OTHER_MEMBER_ACTIONS = ["issue-presigned-urls", "get-learning-status", "list-drafts", "delete-draft"]
ADMIN_ACTOR = SimpleNamespace(user_id="u_aaaaaaaaaaaaaaaa")


def _grants_key(user_id):
    return f"users/{user_id}/metadata/grants.json"


def _ctx(action, role="member"):
    return RequestContext(action, ACTING_USER_ID, role, {"userId": ACTING_USER_ID, "role": role})


def test_grant_gate_symbols_are_removed():
    for name in ("requires_grant", "check_grant", "BEDROCK_ACTIONS", "_grant_claimed"):
        assert not hasattr(access_controller, name), name


@pytest.mark.parametrize("action", MEMBER_SERVICE_ACTIONS + ["get-result"])
@pytest.mark.parametrize("body", [{}, {"grantId": "g_ffffffffffffffff"}, {"grantId": "bogus", "role": "admin", "userId": "u_x", "tier": "lite"}])
def test_authorize_ignores_body_grant_identity_and_tier(action, body):
    ctx = access_controller.authorize(_ctx(action), body, now=1)
    assert ctx.tier == access_controller.TIER_QUALITY
    assert (ctx.user_id, ctx.role) == (ACTING_USER_ID, "member")


def test_authorize_does_no_storage_io(s3_bucket, s3_calls):
    s3_calls.clear()
    access_controller.authorize(_ctx("generate-draft"), {"grantId": "g_" + "0" * 16})
    assert s3_calls.calls == []


@pytest.fixture
def gate(s3_bucket, signing_secret, create_user, make_session_token, s3_calls, monkeypatch):
    import s3store

    importlib.reload(s3store)
    importlib.reload(access_controller)
    import handler

    importlib.reload(handler)
    member = create_user("member1")
    pending = create_user("pending1", status="pending")
    admin = create_user("admin1", role="admin")
    calls = []

    def make_stub(name):
        def stub(body, ctx):
            calls.append((name, ctx.tier))
            return {"ran": name}

        return stub

    for name in MEMBER_SERVICE_ACTIONS + OTHER_MEMBER_ACTIONS + ["get-result"]:
        monkeypatch.setitem(handler.DISPATCH, name, make_stub(name))

    def send(token, body):
        resp = handler.handler({"headers": {"X-Mablop-Token": token}, "body": json.dumps(body)})
        return resp["statusCode"], json.loads(resp["body"])

    return SimpleNamespace(
        send=send, calls=calls, s3_calls=s3_calls, member_id=member["userId"],
        member_token=make_session_token(member["userId"]),
        pending_token=make_session_token(pending["userId"]),
        admin_token=make_session_token(admin["userId"]),
    )


@pytest.mark.parametrize("action", MEMBER_SERVICE_ACTIONS)
def test_approved_member_runs_service_without_grant_and_reads_no_grants_file(gate, action):
    gate.s3_calls.clear()
    status, body = gate.send(gate.member_token, {"action": action, "kind": "learn"})
    assert (status, body) == (200, {"ran": action})
    assert gate.calls == [(action, access_controller.TIER_QUALITY)]
    assert gate.s3_calls.count("GetObject", _grants_key(gate.member_id)) == 0


@pytest.mark.parametrize("action", MEMBER_SERVICE_ACTIONS)
def test_body_grant_id_is_ignored_even_when_invalid_or_revoked(gate, action):
    gate.s3_calls.clear()
    status, _ = gate.send(gate.member_token, {"action": action, "grantId": "g_ffffffffffffffff", "role": "admin", "userId": "u_other"})
    assert status == 200
    assert gate.s3_calls.count("GetObject", _grants_key(gate.member_id)) == 0


def test_revoked_grant_does_not_change_member_access(gate):
    grant_id = grant_service.request({}, SimpleNamespace(user_id=gate.member_id), now=int(time.time()))["grant"]["id"]
    grant_service.admin_approve({"userId": gate.member_id, "grantId": grant_id, "expiresInDays": 30}, ADMIN_ACTOR)
    grant_service.admin_revoke({"userId": gate.member_id, "grantId": grant_id}, ADMIN_ACTOR)
    assert gate.send(gate.member_token, {"action": "generate-draft", "grantId": grant_id})[0] == 200


def test_grant_records_remain_readable_for_compatibility(gate):
    grant_service.request({}, SimpleNamespace(user_id=gate.member_id), now=int(time.time()))
    listed = grant_service.list_mine({}, SimpleNamespace(user_id=gate.member_id))
    assert listed["grants"]


@pytest.mark.parametrize("action", MEMBER_SERVICE_ACTIONS)
def test_unapproved_member_is_rejected_before_the_action(gate, action):
    status, body = gate.send(gate.pending_token, {"action": action})
    assert status == 401
    assert gate.calls == []


@pytest.mark.parametrize("action", MEMBER_SERVICE_ACTIONS)
def test_admin_still_cannot_run_member_service_actions(gate, action):
    status, body = gate.send(gate.admin_token, {"action": action})
    assert status == 403
    assert gate.calls == []
