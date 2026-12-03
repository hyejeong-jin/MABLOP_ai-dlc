"""Property 2 preservation baselines for research, access, and user isolation.

These tests intentionally exercise the pre-existing contracts through their public
boundaries.  Fixtures contain synthetic data only; no credentials or prompts are
persisted.
"""
import importlib
import json
from types import SimpleNamespace

import pytest
from hypothesis import given, settings, strategies as st

import access_controller
import contracts
import grant_service
import research
from contracts import research as research_contracts
from errors import MablopError


KEYWORD = "제주 여행 준비물"
LINKS = [
    "https://one.example/a",
    "https://two.example/b",
    "https://three.example/c",
]
NOW = 1_800_000_000


@pytest.fixture
def handler_module(s3_bucket, signing_secret):
    import s3store
    import handler

    importlib.reload(s3store)
    importlib.reload(access_controller)
    importlib.reload(handler)
    access_controller._window = None
    return handler


def _event(action, token, **fields):
    return {
        "headers": {"X-Mablop-Token": token} if token else {},
        "body": json.dumps({"action": action, **fields}, ensure_ascii=False),
    }


def _body(response):
    return json.loads(response["body"])


def _member_with_grant(create_user, make_session_token, login_id="preserve-member", *, user_id=None):
    user = create_user(login_id, **({"user_id": user_id} if user_id else {}))
    grant_id = grant_service.request({}, SimpleNamespace(user_id=user["userId"]), now=NOW)["grant"]["id"]
    grant_service.admin_approve(
        {"userId": user["userId"], "grantId": grant_id, "expiresInDays": 30},
        SimpleNamespace(user_id="u_aaaaaaaaaaaaaaaa"),
        now=NOW,
    )
    return user, make_session_token(user["userId"]), grant_id


def test_voc_source_types_keep_existing_allowlist_and_reject_research_contract_values():
    valid = {
        "sourceId": "src_voc",
        "sourceType": "voc",
        "status": "succeeded",
        "normalizedUrl": "https://example.com/voc",
    }
    for source_type in ("primary-link", "web-search", "voc"):
        source = {**valid, "sourceType": source_type}
        assert research_contracts.validate_source(source)["sourceType"] == source_type

    for source_type in ("keyword-research", "unknown"):
        with pytest.raises(MablopError) as exc:
            research_contracts.validate_voc_source_type(source_type)
        assert exc.value.message == "sourceType is invalid"

    for source_type in ("google-ai-overview", "gemini-web", "gemini-ai-overview"):
        source = {**valid, "sourceType": source_type}
        assert research_contracts.validate_info_source(source)["sourceType"] == source_type


def test_voc_create_list_update_and_admin_reply_remain_user_scoped(
    handler_module, create_user, make_session_token, acting_user_id, other_user_id
):
    member = create_user("voc-preserve-member", user_id=acting_user_id)
    admin = create_user("voc-preserve-admin", user_id=other_user_id, role="admin")
    member_token = make_session_token(member["userId"])
    admin_token = make_session_token(admin["userId"])

    created = _body(handler_module.handler(_event(
        "create-voc", member_token, category="suggestion", title="보존 기준", body="합성 VOC 내용"
    )))['voc']
    assert created["ownerId"] == acting_user_id
    assert _body(handler_module.handler(_event("list-voc", member_token)))["records"][0]["vocId"] == created["vocId"]

    updated = _body(handler_module.handler(_event(
        "update-voc", member_token, vocId=created["vocId"], title="수정된 기준"
    )))['voc']
    assert updated["title"] == "수정된 기준"

    replied = _body(handler_module.handler(_event(
        "admin-reply", admin_token, ownerId=acting_user_id, vocId=created["vocId"], body="합성 답변"
    )))['voc']
    assert replied["reply"]["body"] == "합성 답변"

    # Another member (not the admin, who is blocked from member VOC actions) cannot see the record.
    outsider_token = make_session_token(create_user("voc-preserve-outsider")["userId"])
    foreign = handler_module.handler(_event("get-voc", outsider_token, vocId=created["vocId"]))
    assert foreign["statusCode"] == 404
    assert _body(handler_module.handler(_event("list-voc", outsider_token)))["records"] == []


def test_existing_link_research_preserves_cardinality_ssrf_partial_and_budget():
    fetched = []

    def fetch(url):
        fetched.append(url)
        if url.endswith("/bad"):
            raise OSError("synthetic upstream failure")
        return {"excerpt": "synthetic source"}

    result = research.run_research(
        ["https://example.com/good", "https://example.com/bad", "https://example.com/other"], fetch
    )
    assert result["status"] == "partial"
    assert [source["status"] for source in result["sources"]] == ["succeeded", "failed", "succeeded"]
    assert result["sources"][1]["errorCode"] == "OSError"
    assert fetched == ["https://example.com/good", "https://example.com/bad", "https://example.com/other"]

    with pytest.raises(research.ResearchCardinalityError):
        research.run_research(["https://example.com/a"] * 6, lambda url: fetched.append(url))
    with pytest.raises(research.URLValidationError):
        research.validate_primary_links(["https://example.com/a", "http://127.0.0.1/private"])

    budget_fetches = []
    exhausted = research.run_research(
        LINKS, lambda url: budget_fetches.append(url) or "source", budget={"maxRequests": 0}
    )
    assert exhausted["status"] == "budget-exhausted"
    assert "maxRequests_reached" in exhausted["controls"]
    assert budget_fetches == []


def test_existing_research_cache_hit_and_miss_are_stable(handler_module, monkeypatch, create_user, make_session_token):
    import bedrock

    user, token, grant_id = _member_with_grant(create_user, make_session_token, "cache-preserve")
    calls = {"fetch": 0, "bedrock": 0}

    monkeypatch.setattr(handler_module, "_research_fetch", lambda url: calls.__setitem__("fetch", calls["fetch"] + 1) or "source")
    monkeypatch.setattr(handler_module.research, "default_search_provider", lambda: None)
    monkeypatch.setattr(bedrock, "text_generate", lambda *args, **kwargs: calls.__setitem__("bedrock", calls["bedrock"] + 1) or '{"facts": []}')

    def run():
        return handler_module.handler(_event("run-research", token, grantId=grant_id, keyword=KEYWORD, links=[{"url": link} for link in LINKS]))

    first = _body(run())
    counts = dict(calls)
    second = _body(run())
    assert first["cacheHit"] is False
    assert second["cacheHit"] is True
    assert second["runId"] == first["runId"]
    assert calls == counts
    import s3store
    assert s3store.key_exists(
        s3store.user_key("metadata/research-runs/index.json", user["userId"])
    )


def test_bedrock_grant_approval_expiry_and_owner_checks_are_unchanged(s3_bucket, create_user):
    owner = create_user("grant-owner")
    other = create_user("grant-other")
    grant_id = grant_service.request({}, SimpleNamespace(user_id=owner["userId"]), now=NOW)["grant"]["id"]
    ctx = access_controller.RequestContext("generate-draft", owner["userId"], "member", {})

    with pytest.raises(MablopError) as pending:
        access_controller.check_grant(ctx, {"grantId": grant_id}, now=NOW)
    assert pending.value.code == "forbidden"

    grant_service.admin_approve(
        {"userId": owner["userId"], "grantId": grant_id, "expiresInDays": 7},
        SimpleNamespace(user_id="u_aaaaaaaaaaaaaaaa"), now=NOW,
    )
    assert access_controller.check_grant(ctx, {"grantId": grant_id}, now=NOW + 1) is None

    with pytest.raises(MablopError) as foreign:
        access_controller.check_grant(
            access_controller.RequestContext("generate-draft", other["userId"], "member", {}),
            {"grantId": grant_id}, now=NOW + 1,
        )
    assert foreign.value.code == "forbidden"

    with pytest.raises(MablopError) as expired:
        access_controller.check_grant(ctx, {"grantId": grant_id}, now=NOW + 8 * 86400)
    assert expired.value.code == "forbidden"


def test_unselected_draft_provider_keeps_existing_grant_gate():
    assert access_controller.requires_grant("generate-draft", {"kind": "draft"}, "member") is False
    assert access_controller.requires_grant("generate-draft", {}, "member") is False
    assert access_controller.requires_grant("generate-draft", {"grantId": "g_" + "0" * 16}, "member") is True


@settings(max_examples=20, deadline=None)
@given(st.lists(st.sampled_from(LINKS), min_size=0, max_size=5))
def test_property_existing_safe_link_inputs_preserve_source_order_and_failure_contract(links):
    """**Validates: Requirements 2.2, 3.3, 3.4, 3.8**"""
    fetched = []
    result = research.run_research(links, lambda url: fetched.append(url) or {"excerpt": "synthetic"})
    assert len(result["sources"]) == len(links)
    assert fetched == [research.normalize_url(link) for link in links]
    assert [source["sourceId"] for source in result["sources"]] == [f"src_{i:02d}" for i in range(1, len(links) + 1)]
    assert result["summary"]["sourceIds"] == [source["sourceId"] for source in result["sources"]]
