"""Account_Approval based access (task 6.3; Req 10.1~10.7, 11.2~11.3, 12.5).

Real ``handler.handler`` with moto S3 and fake providers (no network, no AWS). Approved members use
research / style / draft / chat / VOC without any Grant. Pending, rejected and disabled accounts are
blocked. Body ``userId`` / ``role`` / ``grantId`` never change authorization or data scope. Legacy Grant
data stays readable through the deprecated grant actions but never influences service authorization.
"""
import importlib
import json
from types import SimpleNamespace

import pytest

import access_controller
import bedrock
import chat_service
import grant_service

SUMMARY = json.dumps(
    {"overview": "요약", "sections": [{"heading": "h", "points": [{"text": "t", "sourceIds": ["src_01"]}]}],
     "titleIdeas": [], "keywords": []},
    ensure_ascii=False,
)
ADMIN_ACTOR = SimpleNamespace(user_id="u_aaaaaaaaaaaaaaaa")
SPOOFS = [
    {},
    {"grantId": "g_ffffffffffffffff"},
    {"role": "admin"},
    {"userId": "u_ffffffffffffffff", "ownerId": "u_ffffffffffffffff", "role": "admin", "grantId": "bogus", "tier": "lite"},
]


@pytest.fixture
def api(s3_bucket, signing_secret, create_user, make_session_token, monkeypatch):
    import s3store

    importlib.reload(s3store)
    importlib.reload(access_controller)
    import handler

    importlib.reload(handler)
    access_controller._window = None
    monkeypatch.setattr(handler, "_research_fetch", lambda url: f"본문 {url} " * 5)
    monkeypatch.setattr(handler.research, "default_search_provider", lambda: None)
    monkeypatch.setenv("MABLOP_STYLE_MODEL", "style-model-stub")
    monkeypatch.setattr(
        bedrock, "text_generate",
        lambda prompt, model, max_tokens=None, **k: json.dumps({"tone": "t"}) if model == "style-model-stub"
        else SUMMARY if "source" in prompt else "# 제목\n\n본문",
    )
    monkeypatch.setattr(bedrock, "embed", lambda text: [1.0, 2.0, 3.0, 4.0])
    monkeypatch.setenv("MABLOP_MAX_RATE", "1000000")
    chat_service.set_provider(lambda r: {"assistantMessage": "ok", "markdown": r["markdown"] + "!", "provider": "fake", "model": "m"})

    def send(token, body):
        resp = handler.handler({"headers": {"X-Mablop-Token": token}, "body": json.dumps(body, ensure_ascii=False)})
        return resp["statusCode"], json.loads(resp["body"])

    users = {
        "member": create_user("member1"),
        "other": create_user("other1"),
        "pending": create_user("pending1", status="pending"),
        "rejected": create_user("rejected1", status="rejected", approved_at=None),
        "disabled": create_user("disabled1", status="disabled"),
        "admin": create_user("admin1", role="admin"),
    }
    tokens = {k: make_session_token(v["userId"]) for k, v in users.items()}
    yield SimpleNamespace(send=send, users=users, tokens=tokens, s3store=s3store, handler=handler)
    chat_service.set_provider(None)


def _service_requests(draft_id="d1"):
    return [
        {"action": "run-research", "keyword": "제주 스냅", "links": [{"url": "https://one.example/a"}]},
        {"action": "learn-style", "pastedTexts": [{"postId": "p1", "text": "안녕 " * 120}]},
        {"action": "generate-draft", "title": "제목", "imageKeys": []},
        {"action": "create-draft-session", "draftId": draft_id},
        {"action": "create-voc", "category": "suggestion", "title": "제목", "body": "내용"},
        {"action": "list-voc"},
    ]


def _seed_draft(api, who="member", draft_id="d1"):
    api.s3store.put_bytes(f"users/{api.users[who]['userId']}/generated-posts/{draft_id}.md", b"# T")


def test_approved_member_uses_every_service_without_grant(api):
    _seed_draft(api)
    for req in _service_requests():
        status, body = api.send(api.tokens["member"], req)
        assert status == 200, (req["action"], body)
    sid = api.send(api.tokens["member"], {"action": "list-draft-sessions"})[1]["sessions"][0]["sessionId"]
    status, body = api.send(api.tokens["member"], {"action": "send-chat-turn", "sessionId": sid, "message": "m", "clientTurnId": "c1"})
    assert status == 200 and body["turn"]["turnNo"] == 1
    # No grants file was ever created or required.
    assert not api.s3store.key_exists(f"users/{api.users['member']['userId']}/metadata/grants.json")


@pytest.mark.parametrize("who", ["pending", "rejected", "disabled"])
def test_unapproved_or_inactive_members_are_blocked_everywhere(api, who):
    _seed_draft(api, who)
    reqs = _service_requests() + [
        {"action": "send-chat-turn", "sessionId": "s", "message": "m", "clientTurnId": "c"},
        {"action": "list-drafts"},
        {"action": "get-usage"},
    ]
    for req in reqs:
        status, body = api.send(api.tokens[who], {**req, "role": "admin", "grantId": "g_ffffffffffffffff"})
        assert status in (401, 403), (req["action"], status)
        assert body["error"]["code"] in ("unauthorized", "forbidden")
    uid = api.users[who]["userId"]
    keys = {o["key"] if isinstance(o, dict) else o for o in api.s3store.list_keys(f"users/{uid}/")}
    assert not any("research" in k or "chat" in k or "voc" in k for k in keys)


@pytest.mark.parametrize("spoof", SPOOFS)
def test_body_identity_fields_do_not_change_authorization(api, spoof):
    # A member cannot become admin or another user by body fields.
    for action in ("admin-list-users", "admin-cost-summary", "admin-list-voc", "admin-grant-list", "admin-gemini-key-status"):
        status, body = api.send(api.tokens["member"], {"action": action, **spoof})
        assert status == 403 and body["error"]["code"] == "forbidden", action
    # An admin cannot become a member service user by body fields.
    for req in _service_requests():
        status, body = api.send(api.tokens["admin"], {**req, **spoof})
        assert status == 403, req["action"]
    # Unapproved stays blocked regardless of body fields.
    assert api.send(api.tokens["pending"], {"action": "run-research", "keyword": "k", **spoof})[0] == 401


@pytest.mark.parametrize("spoof", SPOOFS)
def test_body_identity_fields_do_not_change_data_scope(api, spoof):
    other_id = api.users["other"]["userId"]
    member_id = api.users["member"]["userId"]
    spoof = {**spoof, "userId": other_id, "ownerId": other_id}
    status, run = api.send(api.tokens["member"], {"action": "run-research", "keyword": "제주 스냅", "links": [{"url": "https://one.example/a"}], **spoof})
    assert status == 200
    status, draft = api.send(api.tokens["member"], {"action": "generate-draft", "title": "제목", "imageKeys": [], **spoof})
    assert status == 200 and draft["draftKey"].startswith(f"users/{member_id}/")
    assert api.send(api.tokens["member"], {"action": "create-voc", "category": "suggestion", "title": "t", "body": "b", **spoof})[0] == 200
    keys = [o["key"] if isinstance(o, dict) else o for o in api.s3store.list_keys("users/")]
    assert any(k.startswith(f"users/{member_id}/") for k in keys)
    leaked = [k for k in keys if k.startswith(f"users/{other_id}/") and k != f"users/{other_id}/account.json"]
    assert leaked == []
    assert api.send(api.tokens["other"], {"action": "list-research-runs"})[1]["runs"] == []
    assert api.send(api.tokens["other"], {"action": "list-drafts"})[1]["drafts"] == []
    assert api.send(api.tokens["other"], {"action": "get-research-run", "runId": run["runId"], **spoof})[0] == 404


def _legacy_grants(api, content):
    uid = api.users["member"]["userId"]
    api.s3store.put_bytes(f"users/{uid}/metadata/grants.json", content)


@pytest.mark.parametrize("content", [
    b"not json at all",
    json.dumps({"v": 1, "grants": [{"id": "g_" + "1" * 16, "status": "revoked"}]}).encode(),
    json.dumps({"v": 1, "grants": [{"id": "g_" + "2" * 16, "status": "expired", "expiresAt": "2000-01-01T00:00:00.000Z"}]}).encode(),
    json.dumps({"v": 1, "grants": []}).encode(),
])
def test_legacy_grant_data_never_affects_service_authorization(api, content):
    _legacy_grants(api, content)
    status, body = api.send(api.tokens["member"], {"action": "run-research", "keyword": "제주 스냅", "links": [{"url": "https://one.example/a"}]})
    assert status == 200, body
    assert api.send(api.tokens["member"], {"action": "generate-draft", "title": "t", "imageKeys": []})[0] == 200


def test_legacy_grant_actions_stay_readable_and_do_not_grant_access(api):
    member = SimpleNamespace(user_id=api.users["member"]["userId"])
    gid = grant_service.request({}, member)["grant"]["id"]
    grant_service.admin_approve({"userId": member.user_id, "grantId": gid, "expiresInDays": 30}, ADMIN_ACTOR)
    status, body = api.send(api.tokens["member"], {"action": "grant-list-mine"})
    assert status == 200 and [g["id"] for g in body["grants"]] == [gid]
    # An approved Grant on a pending user's own namespace does not unblock the account.
    pid = SimpleNamespace(user_id=api.users["pending"]["userId"])
    pg = grant_service.request({}, pid)["grant"]["id"]
    grant_service.admin_approve({"userId": pid.user_id, "grantId": pg, "expiresInDays": 30}, ADMIN_ACTOR)
    assert api.send(api.tokens["pending"], {"action": "run-research", "keyword": "k", "grantId": pg})[0] == 401
    # Admin can still read the deprecated list but gets no member service access through it.
    assert api.send(api.tokens["admin"], {"action": "admin-grant-list"})[0] == 200
    assert api.send(api.tokens["admin"], {"action": "run-research", "keyword": "k", "grantId": gid})[0] == 403

