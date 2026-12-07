"""Members' own API keys: SSM storage per user, key never returned, drafts and chat use the key."""
import json

import boto3
import pytest
from moto import mock_aws

import user_provider_keys as upk
from errors import MablopError

ANT_KEY = "sk-ant-api03-" + "k" * 40
CALLS = []


def fake_http(method, url, headers, body, timeout):
    CALLS.append({"method": method, "url": url, "headers": headers, "body": body})
    if headers.get("x-api-key") == "sk-ant-api03-" + "x" * 40:
        return 401, {}
    if url.endswith("/v1/models?limit=100"):
        return 200, {"data": [{"id": "claude-opus-4-1"}, {"id": "claude-sonnet-4-5"}]}
    if url.endswith("/v1/messages"):
        return 200, {"content": [{"type": "text", "text": "# 오푸스 초안\n\n본문"}],
                     "usage": {"input_tokens": 10, "output_tokens": 20}}
    return 404, {}


@pytest.fixture
def env(s3_bucket, monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        upk.set_ssm_client(boto3.client("ssm", region_name="us-east-1"))
        upk.set_transport(fake_http)
        CALLS.clear()
        yield
    upk.set_transport(None)
    upk.set_ssm_client(None)


def _register(model="claude-opus-4-1", key=ANT_KEY):
    return upk.register({"provider": "anthropic", "apiKey": key, "model": model}, None)


def test_register_stores_secure_string_and_returns_no_key(env, acting_user_id):
    out = _register()
    assert ANT_KEY not in json.dumps(out)
    assert out["active"] == "anthropic" and out["providers"][0]["model"] == "claude-opus-4-1"
    assert out["providers"][0]["keyHint"].endswith(ANT_KEY[-4:])
    assert "claude-opus-4-1" in out["models"]
    param = upk._ssm().get_parameter(Name=f"/mablop/user-keys/{acting_user_id}/anthropic", WithDecryption=True)
    assert param["Parameter"]["Type"] == "SecureString" and param["Parameter"]["Value"] == ANT_KEY
    assert ANT_KEY not in json.dumps(upk.status({}, None))


def test_rejected_key_is_not_stored(env, acting_user_id):
    with pytest.raises(MablopError) as err:
        _register(key="sk-ant-api03-" + "x" * 40)
    assert err.value.code == "provider_error" and "거부" in err.value.message
    assert upk.status({}, None)["providers"] == []


@pytest.mark.parametrize("provider,key", [("anthropic", "sk-1234"), ("openai", "nope"), ("google", "sk-ant-x"), ("other", ANT_KEY)])
def test_bad_format_or_provider_is_rejected_without_a_call(env, provider, key):
    with pytest.raises(MablopError):
        upk.register({"provider": provider, "apiKey": key}, None)
    assert CALLS == []


def test_generate_uses_key_only_in_header(env):
    _register()
    out = upk.generate("프롬프트")
    assert out["text"].startswith("# 오푸스") and out["model"] == "claude-opus-4-1"
    call = CALLS[-1]
    assert call["headers"]["x-api-key"] == ANT_KEY and ANT_KEY not in call["url"]
    assert call["body"]["model"] == "claude-opus-4-1"


def test_delete_erases_secret_and_metadata(env, acting_user_id):
    _register()
    out = upk.delete({"provider": "anthropic"}, None)
    assert out == {"providers": [], "active": None}
    assert upk._read_secret(acting_user_id, "anthropic") is None
    with pytest.raises(MablopError) as err:
        upk.generate("p")
    assert err.value.code == "provider_unavailable"


def test_purge_user_erases_every_key(env, acting_user_id):
    _register()
    upk.purge_user(acting_user_id)
    assert upk._read_secret(acting_user_id, "anthropic") is None


def test_select_changes_model(env):
    _register()
    out = upk.select({"provider": "anthropic", "model": "claude-sonnet-4-5"}, None)
    assert out["providers"][0]["model"] == "claude-sonnet-4-5"


def test_provider_errors_never_echo_the_key(env, monkeypatch):
    _register()
    monkeypatch.setattr(upk, "_transport", lambda *a: (429, {"error": ANT_KEY}))
    with pytest.raises(MablopError) as err:
        upk.generate("p")
    assert ANT_KEY not in err.value.message and err.value.retryable is True


def test_draft_with_own_key_skips_quota_and_fallback(env, monkeypatch):
    import drafting_engine

    _register()
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda *a, **k: [])
    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", lambda *a, **k: pytest.fail("bedrock called"))
    result = drafting_engine.generate_draft({"title": "t", "draftProvider": "own"})
    assert result["provider"] == "own" and result["model"] == "claude-opus-4-1"
    assert result["cost"] == {"status": "user-paid"} and result["fallbackUsed"] is False
    assert "오푸스" in result["markdown"]


def test_draft_with_own_but_no_key_is_a_clear_error(env):
    import drafting_engine

    with pytest.raises(MablopError) as err:
        drafting_engine.generate_draft({"title": "t", "draftProvider": "own"})
    assert err.value.code == "provider_unavailable"


def test_chat_with_own_key(env):
    import chat_service

    _register()
    monkey = {"text": None}

    def fake(method, url, headers, body, timeout):
        if url.endswith("/v1/messages"):
            return 200, {"content": [{"type": "text", "text": "도입부를 줄였어요.\n---MARKDOWN---\n# 고친 본문"}]}
        return fake_http(method, url, headers, body, timeout)

    upk.set_transport(fake)
    out = chat_service.default_provider({"message": "줄여줘", "markdown": "# 본문", "history": [], "role": "r",
                                         "chatProvider": "own"})
    assert out["provider"] == "own" and out["markdown"] == "# 고친 본문" and out["cost"] == {"status": "user-paid"}


def test_admin_is_blocked_and_member_routes(s3_bucket, signing_secret, create_user, make_session_token):
    import handler

    admin = create_user("admin1", role="admin")
    resp = handler.handler({"headers": {"X-Mablop-Token": make_session_token(admin["userId"])},
                            "body": json.dumps({"action": "user-key-status"})})
    assert resp["statusCode"] == 403
    member = create_user("member1")
    resp = handler.handler({"headers": {"X-Mablop-Token": make_session_token(member["userId"])},
                            "body": json.dumps({"action": "user-key-status", "userId": "u_ffffffffffffffff"})})
    assert resp["statusCode"] == 200 and json.loads(resp["body"]) == {"providers": [], "active": None}