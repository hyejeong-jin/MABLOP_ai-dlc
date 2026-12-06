"""Task 5.2: draft provider selection and Bedrock Grant regression guards."""
import pytest

import drafting_engine
import gemini_key_store
import gemini_policy
from errors import MablopError


def test_missing_provider_defaults_to_bedrock():
    assert gemini_policy.validate_draft_provider(None) == "bedrock"
    assert gemini_policy.validate_draft_provider("") == "bedrock"


def test_provider_selection_rejects_unknown_provider():
    with pytest.raises(MablopError) as exc:
        gemini_policy.validate_draft_provider("openai")
    assert exc.value.code == "validation_error"


def test_gemini_key_is_injected_only_into_transport(monkeypatch):
    calls = []
    monkeypatch.setattr(gemini_key_store, "get_active_secret", lambda: "AIza" + "x" * 24)
    drafting_engine.set_gemini_transport(
        lambda **kwargs: calls.append(kwargs) or {"text": "# draft"}
    )
    try:
        result = drafting_engine.gemini_generate("private prompt", "gemini-test")
    finally:
        drafting_engine.set_gemini_transport(None)
    assert result == "# draft"
    assert calls[0]["api_key"].startswith("AIza")
    assert "api_key" not in result


def test_gemini_without_active_key_does_not_call_transport(monkeypatch):
    called = []
    monkeypatch.setattr(gemini_key_store, "get_active_secret", lambda: None)
    drafting_engine.set_gemini_transport(lambda **kwargs: called.append(kwargs))
    try:
        with pytest.raises(MablopError) as exc:
            drafting_engine.gemini_generate("private prompt", "gemini-test")
    finally:
        drafting_engine.set_gemini_transport(None)
    assert exc.value.code == "provider_unavailable"
    assert called == []


def test_fallback_requires_request_and_policy_opt_in(monkeypatch):
    monkeypatch.delenv("MABLOP_ALLOW_GEMINI_BEDROCK_FALLBACK", raising=False)
    assert gemini_policy.fallback_allowed(True) is False
    monkeypatch.setenv("MABLOP_ALLOW_GEMINI_BEDROCK_FALLBACK", "true")
    assert gemini_policy.fallback_allowed(True) is True
    assert gemini_policy.fallback_allowed(False) is False


def _fake_engine(monkeypatch, available):
    import provider_adapters
    monkeypatch.setattr(drafting_engine, "provider_available", lambda name: name in available)
    return provider_adapters


def test_default_provider_is_cost_first_usable_provider(monkeypatch):
    import provider_policy
    monkeypatch.delenv("MABLOP_PROVIDER_DEFAULT", raising=False)
    monkeypatch.delenv("MABLOP_PROVIDER_FALLBACK_ORDER", raising=False)
    assert provider_policy.select_default_provider(lambda n: True) == "gemini"
    assert provider_policy.select_default_provider(lambda n: n == "bedrock") == "bedrock"


def test_generate_from_prompt_routes_deepseek_through_adapter(monkeypatch):
    import provider_adapters
    import s3store
    import draft_history
    gemini_key_store.reset_for_tests()
    store = gemini_key_store.InMemorySecretStore()
    store.put("deepseek/api-key", "sk-" + "d" * 24)
    seen = []
    provider_adapters.set_deepseek_transport(
        lambda **kw: seen.append(kw) or {"choices": [{"message": {"content": "# ds draft"}}]}, store
    )
    monkeypatch.setattr(s3store, "user_key", lambda k: "users/u/" + k)
    monkeypatch.setattr(s3store, "put_bytes", lambda *a, **k: None)
    monkeypatch.setattr(draft_history, "record", lambda *a, **k: None)
    try:
        result = drafting_engine.generate_from_prompt("p", 0, provider="deepseek")
    finally:
        provider_adapters.set_deepseek_transport(None)
    assert result["markdown"] == "# ds draft"
    assert result["provider"] == "deepseek"
    assert "sk-" not in str(result)
    assert seen[0]["api_key"].startswith("sk-")


def test_deepseek_selection_without_key_is_rejected(monkeypatch):
    import provider_adapters
    provider_adapters.set_deepseek_transport(None)
    monkeypatch.setattr(drafting_engine.s3store, "assert_own_image_keys", lambda keys: None)
    with pytest.raises(MablopError) as exc:
        drafting_engine.generate_draft({"draftProvider": "deepseek"})
    assert exc.value.code == "quota_exceeded"
