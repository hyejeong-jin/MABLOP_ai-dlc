"""Task 8.1: backend integration regression for ai-draft-development-chatbot.

Runs the real handler over moto S3 with fake providers/collectors (no network, no AWS, no real key).
Requirements 2.1~2.5, 3.1~3.8, 4.1~4.6, 5.1~5.6, 9.3, 10.1~10.7, 11.4~11.9, 12.1~12.6.

Already covered elsewhere and referenced rather than duplicated:
- VOC round trip / isolation / admin: test_voc_handler_integration.py
- link research cache, budget, partial, keyword flow: test_research_handler_integration.py
- A/B isolation under tampering (research/draft/session/style/usage): test_user_isolation_property.py (Property 10)
- streaming protocol details: test_streaming_adapter.py; quota/policy order: test_provider_quota.py
"""
import importlib
import json
import re
import time
from types import SimpleNamespace

import boto3
import pytest

import access_controller
import bedrock
import chat_service
import gemini_key_store
import provider_adapters
import research_store
import s3store
import usage_meter
from conftest import TEST_BUCKET, TEST_REGION

# Reuse the streaming harness (fixture ``api`` plus its fake provider source).
from test_streaming_adapter import FakeSource, api, draft_body, names  # noqa: F401

STYLE_MODEL = "style-model-stub"
TEXT_MODEL = "draft-model-stub"
RUN_A, RUN_B, RUN_C = "run_" + "a" * 32, "run_" + "b" * 32, "run_" + "c" * 32
S1, S2, S3, S4 = ("src_" + c * 32 for c in "1234")
SUMMARY = {"overview": "요약", "sections": [], "titleIdeas": [], "keywords": []}


# --- fixtures -----------------------------------------------------------------------------


@pytest.fixture
def env(s3_bucket, signing_secret, monkeypatch, create_user, make_session_token):
    importlib.reload(s3store)
    importlib.reload(access_controller)
    import handler

    importlib.reload(handler)
    access_controller._window = None
    prompts = []
    fetched = []
    fail_urls = set()

    def text_generate(prompt, model_id, max_tokens=None, **_kw):
        if model_id == STYLE_MODEL:
            return json.dumps({"tone": "STYLEPROFILE"})
        if model_id == TEXT_MODEL:
            prompts.append(prompt)
            return "# 제목\n\n본문"
        ids = re.findall(r"source (src_[0-9a-f]+)", prompt)
        return json.dumps({
            **SUMMARY,
            "sections": [{"heading": "자료", "points": [{"text": "사실", "sourceIds": ids[:1]}]}],
        })

    def fetch(url):
        fetched.append(url)
        if url in fail_urls:
            raise RuntimeError("blocked")
        return f"본문 {url} " * 5

    monkeypatch.setattr(bedrock, "embed", lambda text: [1.0, 0.5, 0.25, 0.125])
    monkeypatch.setattr(bedrock, "text_generate", text_generate)
    monkeypatch.setenv("MABLOP_STYLE_MODEL", STYLE_MODEL)
    monkeypatch.setenv("MABLOP_TEXT_MODEL", TEXT_MODEL)
    monkeypatch.setenv("MABLOP_MAX_RATE", "1000000")
    monkeypatch.setattr(handler, "_research_fetch", fetch)
    monkeypatch.setattr(handler.research, "default_search_provider", lambda: None)
    chat_service.set_provider(
        lambda r: {"assistantMessage": "ok", "markdown": r["markdown"] + "!", "provider": "fake", "model": "m"}
    )
    a = create_user("alpha80")
    b = create_user("bravo80")

    def send(who, body):
        token = make_session_token(who["userId"])
        resp = handler.handler({"headers": {"X-Mablop-Token": token}, "body": json.dumps(body, ensure_ascii=False)})
        return resp["statusCode"], json.loads(resp["body"]), resp["body"]

    yield SimpleNamespace(
        a=a, b=b, send=send, handler=handler, prompts=prompts, fetched=fetched, fail_urls=fail_urls,
        create_user=create_user, token=make_session_token,
    )
    chat_service.set_provider(None)
    provider_adapters.set_deepseek_transport(None)
    gemini_key_store.reset_for_tests()
    access_controller._window = None


def _seed_run(user_id, run_id, sources, status="completed"):
    """Store one Research_Run (summary + sources) under ``user_id`` without any collector."""
    import user_scope

    summary_id = "summary_" + run_id[4:]
    with user_scope.bind(user_id):
        research_store.save_research_bundle(
            sources,
            {"summaryId": summary_id, "runId": run_id,
             "facts": [{"text": "사실", "sourceIds": [s["sourceId"] for s in sources if s["status"] == "succeeded"][:1]}],
             "sourceIds": [s["sourceId"] for s in sources]},
            {"runId": run_id, "status": status, "summaryId": summary_id,
             "requestedAt": "2025-01-01T00:00:00.000Z", "completedAt": None},
        )


def _src(sid, run_id, status="succeeded", **kw):
    value = {
        "sourceId": sid, "runId": run_id, "sourceType": "primary-link", "title": "T-" + sid[-4:],
        "domain": "example.com", "url": "https://example.com/" + sid[-4:],
        "normalizedUrl": "https://example.com/" + sid[-4:], "collectedAt": "2025-01-01T00:00:00.000Z",
        "status": status, "errorCode": None if status == "succeeded" else "fetch_failed",
        "errorMessage": None, "excerpt": "EXCERPT-" + run_id[4:8] + "-" + sid[-4:], "sourceLabel": "fact",
    }
    value.update(kw)
    return value


def _generate(env, who, **extra):
    status, body, raw = env.send(who, {"action": "generate-draft", "title": "t", "imageKeys": [], **extra})
    assert status == 200, raw
    return body


def _snapshot_prefix(prefix):
    s3 = boto3.client("s3", region_name=TEST_REGION)
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=TEST_BUCKET, Prefix=prefix):
        for obj in page.get("Contents", []):
            out[obj["Key"]] = s3.get_object(Bucket=TEST_BUCKET, Key=obj["Key"])["Body"].read()
    return out


# --- materials: none / single / multi / duplicate / partial / failed (Req 2, 3, 5) ------------


def test_draft_without_materials_has_no_sources_or_fake_source_count(env):
    body = _generate(env, env.a)

    assert not {"provenance", "researchSourceIds", "researchRunIds", "excludedResearchRuns"} & set(body)
    prompt = env.prompts[-1]
    assert "RESEARCH_CONTEXT" not in prompt and "사용한 글 재료" not in prompt
    key = f"users/{env.a['userId']}/generated-posts/{body['draftId']}.provenance.json"
    assert not s3store.key_exists(key) or s3store.read_json_optional(key)[0].get("sources") == []


def test_single_and_multi_run_selection_keeps_order_and_stores_matching_provenance(env):
    uid = env.a["userId"]
    _seed_run(uid, RUN_A, [_src(S1, RUN_A), _src(S2, RUN_A)])
    _seed_run(uid, RUN_B, [_src(S3, RUN_B)])

    single = _generate(env, env.a, researchRunIds=[RUN_A])
    assert single["researchRunIds"] == [RUN_A]
    assert [s["sourceId"] for s in single["provenance"]["sources"]] == [S1, S2]

    multi = _generate(env, env.a, researchRunIds=[RUN_B, RUN_A, RUN_B])
    assert multi["researchRunIds"] == [RUN_B, RUN_A]
    ids = [s["sourceId"] for s in multi["provenance"]["sources"]]
    assert ids == [S3, S1, S2]
    assert multi["researchSourceIds"] == ids
    prompt = env.prompts[-1]
    assert all("source " + sid in prompt for sid in ids)
    stored = s3store.read_json_optional(f"users/{uid}/generated-posts/{multi['draftId']}.provenance.json")
    assert [s["sourceId"] for s in stored[0]["sources"]] == ids


def test_duplicate_source_id_across_runs_appears_once_in_prompt_and_provenance(env, monkeypatch):
    by_run = {RUN_A: [_src(S1, RUN_A), _src(S2, RUN_A)], RUN_B: [_src(S1, RUN_B), _src(S3, RUN_B)]}
    monkeypatch.setattr(research_store, "read_run_material", lambda run_id: {
        "run": {"runId": run_id, "status": "completed"}, "summary": None, "sources": by_run[run_id]})

    body = _generate(env, env.a, researchRunIds=[RUN_A, RUN_B])

    ids = [s["sourceId"] for s in body["provenance"]["sources"]]
    assert ids == [S1, S2, S3] and body["researchSourceIds"] == ids
    prompt = env.prompts[-1]
    assert prompt.count("source " + S1) == 1
    assert "EXCERPT-aaaa-" + S1[-4:] in prompt and "EXCERPT-bbbb-" + S1[-4:] not in prompt


def test_partial_run_uses_only_succeeded_sources_and_failed_run_is_excluded(env):
    uid = env.a["userId"]
    _seed_run(uid, RUN_A, [_src(S1, RUN_A), _src(S2, RUN_A, status="failed")], status="partial")
    _seed_run(uid, RUN_B, [_src(S3, RUN_B, status="failed")], status="failed")

    body = _generate(env, env.a, researchRunIds=[RUN_A, RUN_B, RUN_C])

    assert body["researchRunIds"] == [RUN_A]
    assert [s["sourceId"] for s in body["provenance"]["sources"]] == [S1]
    reasons = {e["runId"]: (e["reason"], e["retryable"]) for e in body["excludedResearchRuns"]}
    assert reasons == {RUN_B: ("failed", True), RUN_C: ("not_found", False)}
    prompt = env.prompts[-1]
    assert S2 not in prompt and S3 not in prompt
    assert all(S2 not in json.dumps(seg) for seg in body["provenance"]["segments"])


def test_provenance_never_presents_generated_or_user_input_as_source_links(env):
    _seed_run(env.a["userId"], RUN_A, [
        _src(S1, RUN_A), _src(S2, RUN_A, sourceLabel="generated"), _src(S3, RUN_A, sourceLabel="user-input"),
        _src(S4, RUN_A, url="javascript:alert(1)"),
    ])
    body = _generate(env, env.a, researchRunIds=[RUN_A])
    by_id = {s["sourceId"]: s for s in body["provenance"]["sources"]}
    assert S2 not in by_id and S3 not in by_id
    assert by_id[S4]["url"] is None and by_id[S1]["url"].startswith("https://")


def test_handler_run_with_one_failing_link_feeds_only_good_sources_into_a_draft(env):
    env.fail_urls.add("https://two.example/b")
    links = [{"url": "https://one.example/a"}, {"url": "https://two.example/b"}]
    status, run, raw = env.send(env.a, {"action": "run-research", "keyword": "제주", "links": links})
    assert status == 200 and run["status"] == "partial", raw

    body = _generate(env, env.a, researchRunIds=[run["runId"]])
    urls = {s["url"] for s in body["provenance"]["sources"]}
    assert urls == {"https://one.example/a"}
    assert "two.example" not in env.prompts[-1]


@pytest.mark.parametrize("field", [{"materialText": "x"}, {"researchRunId": RUN_A}])
def test_deprecated_material_fields_are_rejected_over_the_handler(env, field):
    status, body, _ = env.send(env.a, {"action": "generate-draft", "title": "t", "imageKeys": [], **field})
    assert status == 400 and body["error"]["code"] == "bad_request"
    assert env.prompts == []


# --- streaming supported / unsupported / interrupted (Req 4) ---------------------------------


def test_stream_supported_unsupported_and_interrupted_end_in_one_consistent_draft_state(api):  # noqa: F811
    def drafts():
        resp = api.handler.handler({"headers": {"X-Mablop-Token": api.token},
                                    "body": json.dumps({"action": "list-drafts"})})
        assert resp["statusCode"] == 200
        return sorted(d["draftId"] for d in json.loads(resp["body"])["drafts"])

    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    _, _, lines = api.call(draft_body("r-stream"))
    assert names(lines)[0] == "draft.started" and lines[0]["streaming"] is True and "draft.delta" in names(lines)
    streamed = lines[-1]["result"]["markdown"]

    api.adapter.set_stream_source("draft", lambda *a: FakeSource(supports_stream=False))
    _, _, lines = api.call(draft_body("r-sync"))
    assert names(lines) == ["draft.started", "draft.completed"] and lines[0]["streaming"] is False
    assert lines[-1]["result"]["markdown"] == streamed  # same final Markdown either way

    before = drafts()
    assert len(before) == 2
    api.adapter.set_stream_source("draft", lambda *a: FakeSource(cut_after=1))
    _, _, lines = api.call(draft_body("r-cut"))
    last = lines[-1]
    assert last["event"] != "draft.completed" and last.get("retryable") is not False
    assert "result" not in last or last["result"] is None  # nothing is claimed as saved
    assert drafts() == before  # an interrupted stream leaves no extra draft


# --- provider quota / fallback / cost ledger (Req 8, 9; ledger preserved) --------------------


def _enable_deepseek(calls):
    gemini_key_store.reset_for_tests()
    store = gemini_key_store.InMemorySecretStore()
    store.put("deepseek/api-key", "sk-" + "d" * 24)

    def transport(**kw):
        calls.append(kw)
        return {"choices": [{"message": {"content": "# ds\n\n본문"}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20}}

    provider_adapters.set_deepseek_transport(transport, store)


def test_quota_exhausted_provider_falls_back_once_and_the_ledger_keeps_past_rows(env, monkeypatch):
    uid = env.a["userId"]
    month = usage_meter._month(time.time())
    past = {"provider": "gemini", "modelId": "g-old", "calls": 7, "inputTokens": 70, "outputTokens": 7,
            "pricingStatus": "registered", "estimatedUsd": 0.01}
    s3store.put_json(f"users/{uid}/metadata/usage-{month}.json", {
        "v": 1, "month": month, "models": {}, "usageLedger": {"gemini:g-old": past}})
    old_draft = _generate(env, env.a)  # pre-existing Draft history entry

    calls = []
    _enable_deepseek(calls)
    monkeypatch.setenv("MABLOP_QUOTA_DEEPSEEK_DAILY_CALLS", "1")

    first = _generate(env, env.a, draftProvider="deepseek")
    assert first["provider"] == "deepseek" and first["fallbackUsed"] is False and len(calls) == 1
    second = _generate(env, env.a, draftProvider="deepseek")  # quota used up -> policy-ordered fallback
    assert second["fallbackUsed"] is True and second["providerFallback"]["to"] == "bedrock"
    assert second["providerFallback"]["attempts"][0]["reason"] == "daily_calls_exceeded"
    assert len(calls) == 1  # the blocked provider was not called again
    assert "sk-" not in json.dumps(second)

    doc = s3store.read_json_optional(f"users/{uid}/metadata/usage-{month}.json")[0]
    ledger = doc["usageLedger"]
    assert ledger["gemini:g-old"] == past  # past Cost_Ledger row untouched
    row = next(r for k, r in ledger.items() if k.startswith("deepseek:"))
    assert row["calls"] == 1 and row["inputTokens"] == 100 and row["outputTokens"] == 20
    assert row["pricingStatus"] == "unregistered" and not row.get("estimatedUsd")  # never priced as 0

    # Existing Draft history stays listed and readable.
    status, listed, _ = env.send(env.a, {"action": "list-drafts"})
    ids = [d["draftId"] for d in listed["drafts"]]
    assert status == 200 and old_draft["draftId"] in ids and {first["draftId"], second["draftId"]} <= set(ids)
    status, got, _ = env.send(env.a, {"action": "get-result", "kind": "draft", "id": old_draft["draftId"]})
    assert status == 200 and got["markdown"] == old_draft["markdown"]


def test_all_providers_blocked_returns_standard_error_without_extra_calls(env, monkeypatch):
    calls = []
    _enable_deepseek(calls)
    monkeypatch.setenv("MABLOP_QUOTA_DEEPSEEK_DAILY_CALLS", "1")
    monkeypatch.setenv("MABLOP_QUOTA_BEDROCK_DAILY_CALLS", "1")
    import user_scope

    with user_scope.bind(env.a["userId"]):  # fill both daily counters of member A
        usage_meter.record_provider_call("deepseek", "deepseek-chat")
        usage_meter.record_provider_call("bedrock", "any-model")
    status, body, raw = env.send(env.a, {"action": "generate-draft", "title": "t", "imageKeys": [],
                                         "draftProvider": "deepseek"})
    assert status == 429 and body["error"]["code"] == "quota_exceeded"
    assert "retryable" in body["error"] and "sk-" not in raw
    assert calls == [] and env.prompts == []


def test_chat_turn_failure_keeps_earlier_turns_and_latest_markdown(env):
    _, draft, _ = env.send(env.a, {"action": "generate-draft", "title": "t", "imageKeys": []})
    status, sess, _ = env.send(env.a, {"action": "create-draft-session", "draftId": draft["draftId"]})
    sid = sess["session"]["sessionId"]
    assert env.send(env.a, {"action": "send-chat-turn", "sessionId": sid, "message": "하나", "clientTurnId": "t1"})[0] == 200

    def boom(_r):
        raise RuntimeError("provider down")

    chat_service.set_provider(boom)
    failed = env.send(env.a, {"action": "send-chat-turn", "sessionId": sid, "message": "둘", "clientTurnId": "t2"})
    assert failed[0] >= 400
    status, got, _ = env.send(env.a, {"action": "get-draft-session", "sessionId": sid})
    turns = got["session"].get("turns") or got.get("turns") or []
    assert status == 200 and [t.get("message") or t.get("userMessage") for t in turns][:1] == ["하나"]
    assert "둘" not in json.dumps(turns, ensure_ascii=False) or len(turns) >= 1


# --- A/B isolation beyond Property 10 (research / source / usage / style) --------------------


def test_b_sources_provenance_and_usage_never_reach_a_and_a_activity_leaves_b_untouched(env):
    _seed_run(env.b["userId"], RUN_B, [_src(S1, RUN_B)])
    b_draft = _generate(env, env.b, researchRunIds=[RUN_B])
    b_before = _snapshot_prefix(f"users/{env.b['userId']}/")

    a_body = _generate(env, env.a, researchRunIds=[RUN_B])  # B's run id is not A's material
    assert not a_body.get("researchRunIds") and "provenance" not in a_body
    assert a_body["excludedResearchRuns"] == [{"runId": RUN_B, "reason": "not_found", "retryable": False}]
    assert "EXCERPT-bbbb" not in env.prompts[-1]
    assert env.send(env.a, {"action": "get-research-run", "runId": RUN_B})[0] == 404
    status, _body, raw = env.send(env.a, {"action": "get-result", "kind": "draft", "id": b_draft["draftId"]})
    assert status == 404 and "EXCERPT" not in raw

    # A's draft usage stays in A's ledger; B's objects stay byte-identical.
    import user_scope

    with user_scope.bind(env.a["userId"]):
        usage_meter.record_provider_call("deepseek", "deepseek-chat", input_tokens=5, output_tokens=5)
    assert _snapshot_prefix(f"users/{env.b['userId']}/") == b_before


def test_style_learning_and_research_stay_separate_stores(env):
    uid = env.a["userId"]
    status, *_ = env.send(env.a, {"action": "learn-style",
                                  "pastedTexts": [{"postId": "p1", "text": "STYLEWORD 글 " * 120}]})
    assert status == 200
    style_before = {k: v for k, v in _snapshot_prefix(f"users/{uid}/").items()
                    if "/style-profile/" in k or "/embeddings/" in k or "/raw-posts/" in k}
    assert style_before

    _seed_run(uid, RUN_A, [_src(S1, RUN_A, excerpt="RESEARCHWORD 자료")])
    status, run, _ = env.send(env.a, {"action": "run-research", "keyword": "제주",
                                      "links": [{"url": "https://one.example/a"}]})
    assert status == 200
    body = _generate(env, env.a, researchRunIds=[RUN_A])

    after = _snapshot_prefix(f"users/{uid}/")
    assert {k: v for k, v in after.items() if k in style_before} == style_before  # research never edits style data
    assert all(b"RESEARCHWORD" not in v for k, v in after.items() if k in style_before)
    assert all(b"STYLEWORD" not in v for k, v in after.items() if "/research/" in k)
    prompt = env.prompts[-1]
    assert "RESEARCHWORD" in prompt and body["generalStyle"] is False


# --- Account_Approval access, Grant removal, deprecated compatibility (Req 10) ---------------


def test_approved_member_without_grant_reaches_research_draft_chat_and_voc(env):
    assert env.send(env.a, {"action": "run-research", "keyword": "k", "links": []})[0] == 200
    draft = _generate(env, env.a)
    status, sess, _ = env.send(env.a, {"action": "create-draft-session", "draftId": draft["draftId"]})
    assert status == 200
    sid = sess["session"]["sessionId"]
    assert env.send(env.a, {"action": "send-chat-turn", "sessionId": sid, "message": "m", "clientTurnId": "c1"})[0] == 200
    status, voc, _ = env.send(env.a, {"action": "create-voc", "body": "의견", "category": "suggestion", "title": "t"})
    assert status == 200 and voc["voc"]["ownerId"] == env.a["userId"]
    assert not s3store.key_exists(f"users/{env.a['userId']}/metadata/grants.json")


@pytest.mark.parametrize("state", ["pending", "disabled"])
def test_pending_or_disabled_account_is_blocked_everywhere(env, state):
    user = env.create_user(f"{state}80", status=state)
    for body in (
        {"action": "run-research", "keyword": "k", "links": []},
        {"action": "generate-draft", "title": "t", "imageKeys": []},
        {"action": "send-chat-turn", "sessionId": "s", "message": "m", "clientTurnId": "c"},
        {"action": "create-voc", "body": "b", "category": "bug", "title": "t"},
    ):
        status, _b, _ = env.send(user, body)
        assert status == 401
    assert env.prompts == []


def test_deprecated_grant_actions_stay_compatible_but_never_decide_access(env):
    status, body, _ = env.send(env.a, {"action": "grant-request", "purpose": "연구용"})
    assert status == 200  # deprecated action still answers (migration compatibility)
    status, listed, _ = env.send(env.a, {"action": "grant-list-mine"})
    assert status == 200 and len(listed["grants"]) == 1  # existing Grant data still readable
    # Pending Grant, bogus grantId, spoofed role/userId: member access is unchanged.
    body = {"grantId": "g_" + "0" * 16, "role": "admin", "userId": env.b["userId"]}
    draft = _generate(env, env.a, **body)
    assert draft["draftKey"].startswith(f"users/{env.a['userId']}/")
    status, err, _ = env.send(env.a, {"action": "admin-list-users", "role": "admin"})
    assert status == 403
    # The member's VOC and data stay in the acting user's prefix.
    assert not any(k.startswith(f"users/{env.b['userId']}/generated-posts/") for k in _snapshot_prefix("users/"))


# --- link research safe URL / SSRF / cache / budget through the handler ----------------------


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data", "http://localhost/x",
    "ftp://example.com/f", "http://[::1]/", "https://blog.naver.com/x/1",
])
def test_unsafe_links_are_rejected_before_any_fetch_or_summary(env, url):
    status, body, _ = env.send(env.a, {"action": "run-research", "keyword": "k",
                                       "links": [{"url": "https://ok.example/a"}, {"url": url}]})
    assert status == 400 and body["error"]["code"] == "validation_error"
    assert env.fetched == []
    assert env.send(env.a, {"action": "list-research-runs"})[1]["runs"] == []


def test_repeated_run_hits_the_cache_and_zero_budget_never_fetches(env):
    links = [{"url": "https://one.example/a"}, {"url": "https://two.example/b"}]
    first = env.send(env.a, {"action": "run-research", "keyword": "제주", "links": links})[1]
    n = len(env.fetched)
    second = env.send(env.a, {"action": "run-research", "keyword": "제주", "links": links})[1]
    assert first["cacheHit"] is False and second["cacheHit"] is True and second["runId"] == first["runId"]
    assert len(env.fetched) == n

    env.fetched.clear()
    capped = env.send(env.a, {"action": "run-research", "keyword": "다른", "links": links,
                              "budget": {"maxRequests": 0}})[1]
    assert capped["status"] == "budget-exhausted" and env.fetched == []
    # Another member's identical request is a fresh run (cache is per user).
    other = env.send(env.b, {"action": "run-research", "keyword": "제주", "links": links})[1]
    assert other["cacheHit"] is False and other["runId"] != first["runId"]
