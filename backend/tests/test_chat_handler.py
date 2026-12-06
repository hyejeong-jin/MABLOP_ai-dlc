"""Chat actions through handler.handler (task 4.1; Req 6.6, 9.3, 11.3). Fake provider, moto only."""
import importlib
import json
from types import SimpleNamespace

import pytest

import access_controller
import chat_service
import grant_service

ADMIN_ACTOR = SimpleNamespace(user_id="u_aaaaaaaaaaaaaaaa")
DRAFT_ID = "draft-xyz"


@pytest.fixture
def api(s3_bucket, signing_secret, create_user, make_session_token):
    import s3store

    importlib.reload(s3store)
    importlib.reload(access_controller)
    import handler

    importlib.reload(handler)
    calls = []

    def fake(request):
        calls.append(request)
        return {"assistantMessage": "ok", "markdown": request["markdown"] + "!", "provider": "fake", "model": "m"}

    chat_service.set_provider(fake)

    def send(token, body):
        resp = handler.handler({"headers": {"X-Mablop-Token": token}, "body": json.dumps(body)})
        return resp["statusCode"], json.loads(resp["body"])

    def grant_for(user_id):
        gid = grant_service.request({}, SimpleNamespace(user_id=user_id))["grant"]["id"]
        grant_service.admin_approve({"userId": user_id, "grantId": gid, "expiresInDays": 30}, ADMIN_ACTOR)
        return gid

    member, other, admin = create_user("member1"), create_user("other1"), create_user("admin1", role="admin")
    s3store.put_bytes(f"users/{member['userId']}/generated-posts/{DRAFT_ID}.md", b"# T")
    yield SimpleNamespace(
        send=send, calls=calls, member=member, other=other, grant_for=grant_for,
        mt=make_session_token(member["userId"]), ot=make_session_token(other["userId"]),
        at=make_session_token(admin["userId"]),
    )
    chat_service.set_provider(None)


def test_full_flow_through_handler(api):
    gid = api.grant_for(api.member["userId"])
    status, created = api.send(api.mt, {"action": "create-draft-session", "draftId": DRAFT_ID})
    assert status == 200
    sid = created["session"]["sessionId"]
    assert created["session"]["ownerId"] == api.member["userId"]

    status, sent = api.send(
        api.mt, {"action": "send-chat-turn", "sessionId": sid, "message": "m", "clientTurnId": "c1", "grantId": gid}
    )
    assert status == 200 and sent["markdown"] == "# T!" and sent["turn"]["turnNo"] == 1
    status, resumed = api.send(api.mt, {"action": "resume-chat-turn", "sessionId": sid, "clientTurnId": "c1"})
    assert status == 200 and resumed["turn"] == sent["turn"]
    status, got = api.send(api.mt, {"action": "get-draft-session", "sessionId": sid})
    assert got["markdown"] == "# T!" and len(got["turns"]) == 1
    status, listed = api.send(api.mt, {"action": "list-draft-sessions"})
    assert [s["sessionId"] for s in listed["sessions"]] == [sid]
    assert api.send(api.mt, {"action": "delete-draft-session", "sessionId": sid})[0] == 200
    assert api.send(api.mt, {"action": "get-draft-session", "sessionId": sid})[0] == 404


def test_send_without_grant_runs_for_approved_member(api):
    sid = api.send(api.mt, {"action": "create-draft-session", "draftId": DRAFT_ID})[1]["session"]["sessionId"]
    status, body = api.send(api.mt, {"action": "send-chat-turn", "sessionId": sid, "message": "m", "clientTurnId": "c1"})
    assert status == 200 and body["turn"]["turnNo"] == 1
    assert len(api.calls) == 1


def test_other_user_and_body_identity_fields_cannot_reach_the_session(api):
    gid = api.grant_for(api.member["userId"])
    sid = api.send(api.mt, {"action": "create-draft-session", "draftId": DRAFT_ID})[1]["session"]["sessionId"]
    spoof = {"userId": api.member["userId"], "role": "admin", "ownerId": api.member["userId"]}
    for body in (
        {"action": "get-draft-session", "sessionId": sid, **spoof},
        {"action": "resume-chat-turn", "sessionId": sid, "clientTurnId": "c1", **spoof},
        {"action": "delete-draft-session", "sessionId": sid, **spoof},
    ):
        status, out = api.send(api.ot, body)
        assert (status, out["error"]["code"]) == (404, "not_found")
    assert api.send(api.ot, {"action": "list-draft-sessions", **spoof})[1]["sessions"] == []
    ogid = api.grant_for(api.other["userId"])
    status, out = api.send(
        api.ot, {"action": "send-chat-turn", "sessionId": sid, "message": "m", "clientTurnId": "c1", "grantId": ogid, **spoof}
    )
    assert status == 404 and api.calls == []
    assert api.send(api.mt, {"action": "get-draft-session", "sessionId": sid})[0] == 200
    assert gid


def test_chat_actions_require_authentication_and_are_blocked_for_admin(api):
    for action in sorted(chat_service.CHAT_ACTIONS):
        assert api.send("bad-token", {"action": action})[0] == 401
        status, body = api.send(api.at, {"action": action, "sessionId": "s"})
        assert (status, body["error"]["code"]) == (403, "forbidden")
    assert not hasattr(access_controller, "BEDROCK_ACTIONS")  # Grant gate removed (task 6.1)
    assert chat_service.CHAT_ACTIONS <= access_controller.ADMIN_BLOCKED_ACTIONS
