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
