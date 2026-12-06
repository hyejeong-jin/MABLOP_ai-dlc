"""Baseline for Account_Approval, Grant Gate, key-metadata protection and the Cost_Ledger (task 1.3).

Pins CURRENT behavior at the handler boundary so later changes show up as diffs. Every
downstream action is replaced by a recording stub and every store is moto/in-memory; no real
provider or AWS call is made.

Requirements: 8.6-8.8, 9.1-9.6, 10.1-10.7, 11.1-11.9, 12.5-12.6.
"""
import importlib
import json
import time
from types import SimpleNamespace

import pytest

import access_controller
import auth_messages
import gemini_key_store
import grant_service

ADMIN_ACTOR = SimpleNamespace(user_id="u_aaaaaaaaaaaaaaaa")
GRANT_REQUIRED = auth_messages.GRANT_REQUIRED
RESEARCH, DRAFT, CHAT = "run-research", "generate-draft", "chat"
KEY = "AIza" + "K9_x" * 10


@pytest.fixture
def gate(s3_bucket, signing_secret, create_user, make_session_token, monkeypatch):
    import s3store

    importlib.reload(s3store)
    importlib.reload(access_controller)
    import handler

    importlib.reload(handler)
    gemini_key_store.reset_for_tests()
    gemini_key_store.set_secret_store(gemini_key_store.InMemorySecretStore())
    seen = []

    def stub(name):
        def run(body, ctx):
            seen.append({"action": name, "userId": ctx.user_id, "role": ctx.role, "tier": ctx.tier})
            return {"ran": name}

        return run

    for name in (RESEARCH, DRAFT, "admin-list-users"):
        monkeypatch.setitem(handler.DISPATCH, name, stub(name))

    member = create_user("member1")
    other = create_user("other1")

    def send(token, body):
        resp = handler.handler({"headers": {"X-Mablop-Token": token}, "body": json.dumps(body)})
        return resp["statusCode"], json.loads(resp["body"]), resp["body"]

    def grant_for(user_id):
        gid = grant_service.request({}, SimpleNamespace(user_id=user_id))["grant"]["id"]
        grant_service.admin_approve({"userId": user_id, "grantId": gid, "expiresInDays": 30}, ADMIN_ACTOR)
        return gid

    return SimpleNamespace(
        handler=handler, send=send, seen=seen, grant_for=grant_for, create_user=create_user,
        make_token=make_session_token, member=member, other=other,
        member_token=make_session_token(member["userId"]),
    )


# --- approved member, with / without grant (Req 8.6, 9.1-9.3) ------------------------------


# Task 6.1: Grants no longer gate member services; approval and role are enough.
@pytest.mark.parametrize("action", [RESEARCH])
def test_approved_member_without_grant_runs_research_as_quality(gate, action):
    status, body, _ = gate.send(gate.member_token, {"action": action, "keyword": "k"})
    assert (status, body) == (200, {"ran": action})
    assert gate.seen[-1]["tier"] == "quality"


def test_approved_member_with_grant_runs_research_as_quality(gate):
    gid = gate.grant_for(gate.member["userId"])
    status, body, _ = gate.send(gate.member_token, {"action": RESEARCH, "keyword": "k", "grantId": gid})
    assert (status, body) == (200, {"ran": RESEARCH})
    assert gate.seen[-1]["tier"] == "quality"


def test_draft_tier_is_quality_with_or_without_grant(gate):
    assert gate.send(gate.member_token, {"action": DRAFT})[0] == 200
    assert gate.seen[-1]["tier"] == "quality"
    gid = gate.grant_for(gate.member["userId"])
    assert gate.send(gate.member_token, {"action": DRAFT, "grantId": gid})[0] == 200
    assert gate.seen[-1]["tier"] == "quality"


def test_chat_action_does_not_exist_yet_and_is_rejected_after_authentication(gate):
    """Baseline: there is no chat action; an authenticated call is 400, an anonymous one is 401."""
    status, body, _ = gate.send(gate.member_token, {"action": CHAT, "message": "hi"})
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert CHAT not in gate.handler.DISPATCH
    assert gate.send("bad-token", {"action": CHAT})[0] == 401


# --- unapproved / inactive accounts (Req 8.7, 9.4) -----------------------------------------


@pytest.mark.parametrize("status_value", ["pending", "disabled"])
@pytest.mark.parametrize("action", [RESEARCH, DRAFT, CHAT])
def test_pending_or_disabled_account_token_is_unauthenticated(gate, status_value, action):
    user = gate.create_user(f"{status_value}1", status=status_value)
    status, body, _ = gate.send(gate.make_token(user["userId"]), {"action": action, "grantId": "g_" + "0" * 16})
    assert (status, body["error"]["code"]) == (401, "unauthorized")
    assert body["error"]["message"] == auth_messages.UNAUTHENTICATED
    assert gate.seen == []


def test_token_issued_before_a_credential_change_is_rejected(gate):
    stale = gate.make_token(gate.member["userId"], now_ms=int(time.time() * 1000) - 120_000)
    assert gate.send(stale, {"action": DRAFT})[0] == 401
    assert gate.send(gate.member_token, {"action": DRAFT})[0] == 200


# --- body tampering (Req 9.5, 10.x) --------------------------------------------------------


def test_body_user_id_and_role_never_replace_the_token_identity(gate):
    body = {"action": DRAFT, "userId": gate.other["userId"], "role": "admin", "tier": "quality"}
    assert gate.send(gate.member_token, body)[0] == 200
    assert gate.seen[-1] == {"action": DRAFT, "userId": gate.member["userId"], "role": "member", "tier": "quality"}


def test_body_role_admin_does_not_open_admin_actions_for_a_member(gate):
    status, body, _ = gate.send(gate.member_token, {"action": "admin-list-users", "role": "admin"})
    assert (status, body["error"]["message"]) == (403, auth_messages.ADMIN_REQUIRED)
    assert gate.seen == []


def test_another_users_or_malformed_grant_id_is_ignored(gate):
    foreign = gate.grant_for(gate.other["userId"])
    for body in (
        {"action": RESEARCH, "grantId": foreign},
        {"action": RESEARCH, "grantId": foreign, "userId": gate.other["userId"]},
        {"action": DRAFT, "grantId": foreign},
        {"action": RESEARCH, "grantId": ["x"]},
    ):
        status, payload, _ = gate.send(gate.member_token, body)
        assert (status, payload) == (200, {"ran": body["action"]}), body
        assert gate.seen[-1]["userId"] == gate.member["userId"]


# --- admin key metadata protection (Req 10.x, 11.x) ----------------------------------------


def test_gemini_key_metadata_is_an_allowlist_and_never_contains_the_secret(gate):
    admin = gate.create_user("admin1", role="admin")
    token = gate.make_token(admin["userId"])
    status, body, raw = gate.send(token, {"action": "admin-gemini-key-register", "apiKey": KEY})
    assert status == 200
    assert set(body) == {"configured", "status", "createdAt", "rotatedAt", "lastUsedAt", "keyFingerprint"}
    assert KEY not in raw
    _, status_body, status_raw = gate.send(token, {"action": "admin-gemini-key-status"})
    assert set(status_body) == set(body)
    assert KEY not in status_raw


def test_member_cannot_read_key_status_and_nothing_leaks(gate):
    status, body, raw = gate.send(gate.member_token, {"action": "admin-gemini-key-status"})
    assert (status, body["error"]["message"]) == (403, auth_messages.ADMIN_REQUIRED)
    assert "keyFingerprint" not in raw


# --- Cost_Ledger baseline (Req 11.x, 12.5-12.6) --------------------------------------------


def test_past_ledger_snapshot_keeps_priced_and_unregistered_apart():
    import admin_usage

    result = admin_usage.aggregate_usage({
        "usageLedger": {
            "bedrock:claude-haiku-4-5": {"provider": "bedrock", "modelId": "claude-haiku-4-5", "calls": 3,
                                         "inputTokens": 300, "outputTokens": 30, "pricingStatus": "registered",
                                         "estimatedUsd": 0.0012},
            "gemini:g": {"provider": "gemini", "modelId": "g", "calls": 2, "inputTokens": 20, "outputTokens": 2,
                         "failedCalls": 1, "pricingStatus": "unregistered", "estimatedUsd": 0.5},
        },
        "researchByProvider": {"brave": {"provider": "brave", "modelId": "web", "calls": 4}},
    })
    snapshot = {
        "rows": [(r["provider"], r["modelId"], r["calls"], r["pricingStatus"], r["estimatedUsd"]) for r in result["rows"]],
        "pricedTotalUsd": result["pricedTotalUsd"],
        "unpriced": [(r["provider"], r["estimatedUsd"]) for r in result["unpricedUsage"]],
        "calls": result["calls"],
        "failedCalls": result["failedCalls"],
    }
    assert snapshot == {
        "rows": [("bedrock", "claude-haiku-4-5", 3, "registered", 0.0012),
                 ("brave", "web", 4, "unregistered", None),
                 ("gemini", "g", 2, "unregistered", None)],
        "pricedTotalUsd": 0.0012,
        "unpriced": [("brave", None), ("gemini", None)],
        "calls": 9,
        "failedCalls": 1,
    }


def test_admin_cost_summary_over_handler_is_admin_only_and_ignores_body_user_id(gate):
    admin = gate.create_user("admin2", role="admin")
    import s3store

    s3store.put_json(f"users/{gate.member['userId']}/metadata/usage-2026-09.json", {
        "usageLedger": {"gemini:g": {"provider": "gemini", "modelId": "g", "calls": 1,
                                     "pricingStatus": "unregistered", "estimatedUsd": None}}})
    body = {"action": "admin-cost-summary", "month": "2026-09", "userId": "u_ffffffffffffffff"}
    status, payload, _ = gate.send(gate.member_token, body)
    assert (status, payload["error"]["message"]) == (403, auth_messages.ADMIN_REQUIRED)

    status, payload, _ = gate.send(gate.make_token(admin["userId"]), body)
    assert status == 200
    assert "u_ffffffffffffffff" not in {u["userId"] for u in payload["users"]}
    assert payload["totals"]["pricedTotalUsd"] == 0.0
    assert payload["unpricedTotals"]["calls"] == 1
    member_row = next(u for u in payload["users"] if u["userId"] == gate.member["userId"])
    assert member_row["unpricedUsage"][0]["estimatedUsd"] is None
