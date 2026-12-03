"""Injected provider adapter and plan contracts."""
import pytest

import research_providers as providers


class TransportError(RuntimeError):
    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__("transport failed")


def test_plan_preserves_order_and_explicit_gemini_activation():
    plan = providers.ProviderPlan.from_mapping({"fallback": True, "providers": [
        {"name": "brave", "role": "web-search"},
        {"name": "serpapi", "role": "google-ai-overview"},
        {"name": "gemini-web", "role": "web-search", "enabled": True},
        {"name": "gemini-ai-overview", "role": "google-ai-overview", "enabled": False},
    ]})
    assert [item.name for item in plan.enabled()] == ["brave", "serpapi", "gemini-web"]
    assert plan.as_dict()["providers"][2]["name"] == "gemini-web"


def test_brave_adapter_uses_injected_transport_and_normalizes_results():
    adapter = providers.BraveAdapter(lambda query: {"results": [{"title": "자료", "url": "https://example.com/a", "description": "설명"}]})
    assert adapter.fetch("여행") == [{"title": "자료", "url": "https://example.com/a", "description": "설명", "excerpt": "설명"}]


@pytest.mark.parametrize("error, expected", [
    (TransportError(401), providers.ERROR_AUTH),
    (TransportError(429), providers.ERROR_QUOTA),
    (TimeoutError("timeout"), providers.ERROR_NETWORK),
])
def test_transport_errors_are_standardized(error, expected):
    adapter = providers.GeminiWebAdapter(lambda _query: (_ for _ in ()).throw(error))
    with pytest.raises(providers.ProviderError) as raised:
        adapter.fetch("q")
    assert raised.value.code == expected


def test_empty_and_schema_responses_are_distinct():
    with pytest.raises(providers.ProviderError) as empty:
        providers.BraveAdapter(lambda _query: {"results": []}).fetch("q")
    assert empty.value.code == providers.ERROR_EMPTY
    with pytest.raises(providers.ProviderError) as schema:
        providers.BraveAdapter(lambda _query: {"unexpected": []}).fetch("q")
    assert schema.value.code == providers.ERROR_SCHEMA


def test_plan_falls_back_once_and_records_failed_and_successful_provenance():
    calls = []

    def failed(query):
        calls.append(("brave", query))
        raise providers.ProviderError(providers.ERROR_NETWORK, "offline")

    def succeeded(query):
        calls.append(("gemini", query))
        return {"results": [{"title": "Gemini 자료", "url": "https://example.com/g", "description": "본문"}]}

    sources, controls = providers.execute_provider_plan(
        "제주", "run_" + "a" * 16,
        [{"name": "brave"}, {"name": "gemini-web"}],
        {"brave": providers.BraveAdapter(failed), "gemini-web": providers.GeminiWebAdapter(succeeded)},
    )
    assert calls == [("brave", "제주"), ("gemini", "제주")]
    assert controls == [providers.ERROR_NETWORK]
    assert [source["status"] for source in sources] == ["failed", "succeeded"]
    assert sources[0]["provenance"]["fallback"] is False
    assert sources[1]["provenance"]["fallback"] is True
    assert sources[1]["provenance"]["provider"] == "gemini-web"


def test_plan_does_not_run_gemini_without_an_enabled_plan_entry():
    called = []
    adapter = providers.GeminiWebAdapter(lambda query: called.append(query) or {"results": []})
    sources, controls = providers.execute_provider_plan(
        "q", "run_" + "b" * 16, [{"name": "brave"}],
        {"brave": providers.BraveAdapter(lambda _query: {"results": [{"url": "https://example.com"}] }), "gemini-web": adapter},
    )
    assert called == []
    assert all(source["provider"] == "brave" for source in sources)
    assert providers.ERROR_EMPTY not in controls
