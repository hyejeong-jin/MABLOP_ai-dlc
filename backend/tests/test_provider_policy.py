"""Task 5.1: Provider_Policy records, default/fallback order and adapter key boundary."""
import json

import pytest

import gemini_key_store
import provider_adapters
import provider_policy
from errors import MablopError

GEMINI_KEY = "AIza" + "g" * 24
DEEPSEEK_KEY = "sk-" + "d" * 24


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ("MABLOP_PROVIDER_DEFAULT", "MABLOP_PROVIDER_FALLBACK_ORDER", "MABLOP_PROVIDER_ALLOW_FALLBACK"):
        monkeypatch.delenv(name, raising=False)
    gemini_key_store.reset_for_tests()
    provider_adapters.set_deepseek_transport(None)
    yield
    gemini_key_store.reset_for_tests()
    provider_adapters.set_deepseek_transport(None)


def test_records_are_comparable_and_secret_free():
    view = provider_policy.load_policy().public()
    assert set(view["providers"]) == {"gemini", "deepseek", "bedrock"}
    for record in view["providers"].values():
        assert {"model", "freeQuota", "pricingRef", "region", "privacy", "stream", "priceStatus"} <= set(record)
    blob = json.dumps(view).lower()
    assert "apikey" not in blob and "secret" not in blob and "aiza" not in blob


def test_cost_first_default_and_explicit_fallback_order():
    policy = provider_policy.load_policy()
    assert policy.default_provider == "gemini"
    assert policy.chain() == ["gemini", "deepseek", "bedrock"]
    assert policy.fallback_after("gemini") == ["deepseek", "bedrock"]
    assert policy.fallback_after("bedrock") == ["deepseek"] or policy.fallback_after("bedrock") == []


def test_fallback_disabled_yields_no_fallbacks():
    policy = provider_policy.load_policy({"MABLOP_PROVIDER_ALLOW_FALLBACK": "false"})
    assert policy.chain() == ["gemini"]
    assert policy.fallback_after("gemini") == []


def test_env_overrides_order_without_repeats():
    policy = provider_policy.load_policy(
        {"MABLOP_PROVIDER_DEFAULT": "bedrock", "MABLOP_PROVIDER_FALLBACK_ORDER": "gemini,gemini,bedrock"}
    )
    assert policy.default_provider == "bedrock"
    assert policy.fallback_order == ("gemini",)


def test_unknown_provider_in_policy_is_a_configuration_error():
    with pytest.raises(MablopError) as exc:
        provider_policy.load_policy({"MABLOP_PROVIDER_DEFAULT": "openai"})
    assert exc.value.code == "configuration_error"


def test_default_resolves_to_first_usable_provider():
    policy = provider_policy.load_policy()
    assert policy.resolve_default(lambda n: True) == "gemini"
    assert policy.resolve_default(lambda n: n != "gemini") == "deepseek"
    assert policy.resolve_default(lambda n: n == "bedrock") == "bedrock"
    assert policy.resolve_default(lambda n: False) == "bedrock"


def test_gemini_adapter_passes_key_only_to_transport():
    gemini_key_store.register(GEMINI_KEY, "u_0123456789abcdef")
    seen = []
    adapter = provider_adapters.GeminiAdapter(
        lambda **kw: seen.append(kw) or {"text": "# draft", "usage": {"inputTokens": 3, "outputTokens": 5}}
    )
    result = adapter.generate("prompt", "gemini-test")
    assert seen[0]["api_key"] == GEMINI_KEY
    assert (result.provider, result.text, result.input_tokens, result.output_tokens) == ("gemini", "# draft", 3, 5)
    assert GEMINI_KEY not in repr(result)


def test_gemini_adapter_unavailable_without_active_key_or_transport():
    assert provider_adapters.GeminiAdapter(lambda **kw: {"text": "x"}).available() is False
    gemini_key_store.register(GEMINI_KEY, "u_0123456789abcdef")
    assert provider_adapters.GeminiAdapter(None).available() is False
    assert provider_adapters.GeminiAdapter(lambda **kw: {"text": "x"}).available() is True


def test_transport_error_never_leaks_key():
    gemini_key_store.register(GEMINI_KEY, "u_0123456789abcdef")

    def boom(**kw):
        raise RuntimeError("bad key " + kw["api_key"])

    with pytest.raises(MablopError) as exc:
        provider_adapters.GeminiAdapter(boom).generate("p", "m")
    assert exc.value.code == "provider_error"
    assert GEMINI_KEY not in exc.value.message


def test_deepseek_adapter_uses_secret_store_and_openai_shape():
    store = gemini_key_store.InMemorySecretStore()
    store.put("deepseek/api-key", DEEPSEEK_KEY)
    seen = []
    adapter = provider_adapters.DeepSeekAdapter(
        lambda **kw: seen.append(kw) or {"choices": [{"message": {"content": "본문"}}]}, store
    )
    assert adapter.available() is True
    result = adapter.generate("prompt", "deepseek-chat")
    assert result.text == "본문" and result.provider == "deepseek"
    assert seen[0]["api_key"] == DEEPSEEK_KEY
    assert DEEPSEEK_KEY not in repr(result)


def test_deepseek_without_key_is_unavailable_and_not_called():
    called = []
    adapter = provider_adapters.DeepSeekAdapter(lambda **kw: called.append(kw), gemini_key_store.InMemorySecretStore())
    assert adapter.available() is False
    with pytest.raises(MablopError) as exc:
        adapter.generate("p", "m")
    assert exc.value.code == "provider_unavailable"
    assert called == []


def test_bedrock_adapter_wraps_existing_text_generate(monkeypatch):
    import bedrock
    monkeypatch.setattr(bedrock, "text_generate", lambda prompt, model_id, *a, **k: "bedrock text")
    result = provider_adapters.BedrockAdapter().generate("p", "model-x")
    assert (result.provider, result.model, result.text) == ("bedrock", "model-x", "bedrock text")
