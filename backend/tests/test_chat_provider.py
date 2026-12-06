"""Task 5.4: chat turns go through Provider_Policy (cost-first default, quota, fallback) and the ledger.

Fake transports and moto S3 only; no real provider or AWS call.
"""
import json

import pytest

import chat_service
import draft_session_store as store
import drafting_engine
import gemini_key_store
import provider_adapters
import s3store
import usage_meter
from errors import MablopError

DRAFT_ID = "draft-abc"
KEY = "AIza" + "x" * 24
GOOD = "답변입니다\n---MARKDOWN---\n# 새 본문"
PROMPT_SECRET = "비밀-프롬프트-본문"


@pytest.fixture
def chat(s3_bucket, monkeypatch):
    for name in ("MABLOP_PROVIDER_DEFAULT", "MABLOP_PROVIDER_FALLBACK_ORDER", "MABLOP_PROVIDER_ALLOW_FALLBACK"):
        monkeypatch.delenv(name, raising=False)
    s3store.put_bytes(s3store.user_key(f"generated-posts/{DRAFT_ID}.md"), PROMPT_SECRET.encode("utf-8"))
    chat_service.set_provider(None)
    state = {"gemini": [], "bedrock": []}
    monkeypatch.setattr(gemini_key_store, "get_active_secret", lambda: KEY)
    monkeypatch.setattr(drafting_engine, "provider_available", lambda name: name in state.get("avail", ("gemini", "bedrock")))

    def gemini(**kw):
        state["gemini"].append(kw)
        if state.get("gemini_fail"):
            raise RuntimeError("boom " + kw["api_key"])
        return {"text": GOOD}

    drafting_engine.set_gemini_transport(gemini)
    monkeypatch.setattr(drafting_engine.bedrock, "text_generate",
                        lambda prompt, model: state["bedrock"].append(model) or GOOD)
    yield state
    drafting_engine.set_gemini_transport(None)


def _session():
    return chat_service.create_draft_session({"draftId": DRAFT_ID}, None)["session"]["sessionId"]


def _send(sid, cid="c1", **extra):
    return chat_service.send_chat_turn({"sessionId": sid, "message": "더 간결하게", "clientTurnId": cid, **extra}, None)


def _usage():
    found = s3store.read_json_optional(usage_meter._key(usage_meter._month(usage_meter.time.time())))
    return found[0]


def test_default_chat_uses_cost_first_provider_and_records_chat_feature(chat):
    out = _send(_session())
    assert out["turn"]["provider"] == "gemini" and chat["bedrock"] == []
    assert out["turn"]["streamSupport"] is True and out["turn"]["fallbackUsed"] is False
    assert out["turn"]["cost"] == {"status": "unregistered"}
    assert out["markdown"] == "# 새 본문"
    import admin_usage
    features = {(r["feature"], r["provider"]): r for r in admin_usage.feature_rows(_usage())}
    assert features[("chat", "gemini")]["calls"] == 1
    assert ("draft", "gemini") not in features


def test_chat_falls_back_on_quota_block_to_bedrock_and_flags_it(chat, monkeypatch):
    monkeypatch.setenv("MABLOP_QUOTA_GEMINI_DAILY_CALLS", "1")
    monkeypatch.setattr(drafting_engine, "provider_available", lambda name: name in ("gemini", "bedrock"))
    first = _send(_session(), "c1")
    assert first["turn"]["provider"] == "gemini"
    second = _send(_session(), "c2")  # gemini daily cap reached -> policy fallback
    t = second["turn"]
    assert t["provider"] == "bedrock" and t["fallbackUsed"] is True and t["streamSupport"] is False
    assert t["providerFallback"]["from"] == "gemini" and t["providerFallback"]["to"] == "bedrock"
    assert second["fallbackUsed"] is True and len(chat["gemini"]) == 1


def test_provider_failure_keeps_body_and_user_message_without_leaks(chat):
    sid = _session()
    chat["gemini_fail"] = True
    with pytest.raises(MablopError) as err:
        _send(sid)
    assert err.value.code == "provider_error"
    assert KEY not in str(err.value) and PROMPT_SECRET not in str(err.value.args)
    session = store.get_session(sid)
    assert session["latestTurnNo"] == 0 and store.read_latest(sid) == PROMPT_SECRET
    assert chat["bedrock"] == []  # no fallback without request opt-in and server policy


def test_failure_fallback_needs_request_and_server_opt_in(chat, monkeypatch):
    chat["gemini_fail"] = True
    monkeypatch.setenv("MABLOP_ALLOW_GEMINI_BEDROCK_FALLBACK", "true")
    out = _send(_session(), allowProviderFallback=True)
    assert out["turn"]["provider"] == "bedrock" and out["turn"]["fallbackUsed"] is True


def test_chat_blocked_when_every_provider_is_over_quota(chat, monkeypatch):
    monkeypatch.setenv("MABLOP_QUOTA_BEDROCK_CALL_TOKENS", "0")
    chat["avail"] = ("bedrock",)
    sid = _session()
    with pytest.raises(MablopError) as err:
        _send(sid)
    assert err.value.code == "quota_exceeded" and err.value.retryable is False
    assert store.get_session(sid)["latestTurnNo"] == 0 and chat["bedrock"] == []


def test_turn_record_and_response_hold_no_key_or_raw_prompt(chat):
    out = _send(_session())
    text = json.dumps(out, ensure_ascii=False)
    assert KEY not in text and "prompt" not in out["turn"] and "apiKey" not in text
