"""Task 5.2: provider quota/cost caps, policy-ordered fallback and the blocked-provider error."""
import json

import pytest

import drafting_engine
import errors
import provider_policy
import usage_meter
from errors import MablopError

NOW = 1_792_000_000  # 2026-10-14 (KST)
CLAUDE = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"


def _no_caps():
    return {name: None for name in provider_policy.QUOTA_FIELDS}


# --- quota limits --------------------------------------------------------------------------------

def test_quota_limits_read_env_and_ignore_bad_values():
    env = {"MABLOP_QUOTA_DEEPSEEK_DAILY_CALLS": "3", "MABLOP_QUOTA_DEEPSEEK_MONTHLY_USD": "1.5",
           "MABLOP_QUOTA_DEEPSEEK_CALL_TOKENS": "abc", "MABLOP_QUOTA_DEEPSEEK_MONTHLY_TOKENS": "-1"}
    limits = provider_policy.quota_limits("deepseek", env)
    assert limits["dailyCalls"] == 3 and limits["monthlyUsd"] == 1.5
    assert limits["callTokens"] is None and limits["monthlyTokens"] is None
    assert provider_policy.quota_limits("bedrock", {}) == _no_caps()


def test_gemini_keeps_the_legacy_monthly_limit():
    assert provider_policy.quota_limits("gemini", {})["monthlyCalls"] == 20
    assert provider_policy.quota_limits("gemini", {"MABLOP_GEMINI_MONTHLY_LIMIT": "2"})["monthlyCalls"] == 2
    assert provider_policy.quota_limits(
        "gemini", {"MABLOP_GEMINI_MONTHLY_LIMIT": "2", "MABLOP_QUOTA_GEMINI_MONTHLY_CALLS": "5"}
    )["monthlyCalls"] == 5


def test_no_caps_never_reads_usage(monkeypatch):
    monkeypatch.setattr(usage_meter.s3store, "read_json_optional",
                        lambda key: pytest.fail("usage must not be read without a cap"))
    assert usage_meter.check_provider_quota("bedrock", CLAUDE, limits=_no_caps()) is None


# --- quota checks against the ledger -----------------------------------------------------------

def test_call_and_token_quotas_block_the_next_call(s3_bucket):
    for _ in range(2):
        usage_meter.record_provider_call("deepseek", "deepseek-chat", input_tokens=30, output_tokens=20, now=NOW)
    caps = _no_caps()
    assert usage_meter.check_provider_quota("deepseek", "deepseek-chat", now=NOW, limits={**caps, "dailyCalls": 3}) is None
    assert usage_meter.check_provider_quota("deepseek", "deepseek-chat", now=NOW, limits={**caps, "dailyCalls": 2}) == "daily_calls_exceeded"
    assert usage_meter.check_provider_quota("deepseek", "deepseek-chat", now=NOW, limits={**caps, "monthlyCalls": 2}) == "monthly_calls_exceeded"
    assert usage_meter.check_provider_quota(
        "deepseek", "deepseek-chat", now=NOW, estimated_tokens=1, limits={**caps, "monthlyTokens": 100}
    ) == "monthly_tokens_exceeded"
    # The next KST day has a fresh daily counter, the month counter does not reset.
    tomorrow = NOW + 86400
    assert usage_meter.check_provider_quota("deepseek", "deepseek-chat", now=tomorrow, limits={**caps, "dailyCalls": 2}) is None
    assert usage_meter.check_provider_quota("deepseek", "deepseek-chat", now=tomorrow, limits={**caps, "monthlyCalls": 2}) == "monthly_calls_exceeded"


def test_cache_hits_do_not_use_quota(s3_bucket):
    usage_meter.record_provider_call("deepseek", "deepseek-chat", cache_hit=True, now=NOW)
    limits = {**_no_caps(), "dailyCalls": 1, "monthlyCalls": 1}
    assert usage_meter.check_provider_quota("deepseek", "deepseek-chat", now=NOW, limits=limits) is None


def test_per_call_token_cap_blocks_before_reading_usage():
    limits = {**_no_caps(), "callTokens": 100}
    assert usage_meter.check_provider_quota("bedrock", CLAUDE, estimated_tokens=101, limits=limits) == "call_tokens_exceeded"


def test_cost_cap_uses_registered_prices_and_blocks_unregistered(s3_bucket):
    limits = {**_no_caps(), "monthlyUsd": 0.01}
    # Unregistered price: the cost cap cannot be evaluated and is never treated as $0.
    assert usage_meter.check_provider_quota("deepseek", "deepseek-chat", now=NOW, limits=limits) == "price_unregistered"
    usage_meter.record_provider_call("bedrock", CLAUDE, input_tokens=1000, output_tokens=100, now=NOW)
    assert usage_meter.check_provider_quota("bedrock", CLAUDE, now=NOW, limits=limits) is None  # $0.0045
    usage_meter.record_provider_call("bedrock", CLAUDE, input_tokens=2000, output_tokens=200, now=NOW)
    assert usage_meter.check_provider_quota("bedrock", CLAUDE, now=NOW, limits=limits) == "monthly_cost_exceeded"


# --- policy order --------------------------------------------------------------------------------

def test_next_providers_only_move_forward_in_policy_order():
    policy = provider_policy.load_policy({})
    assert policy.next_providers("gemini") == ["deepseek", "bedrock"]
    assert policy.next_providers("deepseek") == ["bedrock"]
    assert policy.next_providers("bedrock") == []
    assert provider_policy.load_policy({"MABLOP_PROVIDER_ALLOW_FALLBACK": "false"}).next_providers("gemini") == []


def _chain(monkeypatch, blocked, outcomes, **kwargs):
    """Run the chain with fake availability and a fake attempt; returns (result, used, attempts, calls)."""
    calls = []
    monkeypatch.setattr(drafting_engine, "provider_block_reason", lambda name: blocked.get(name))

    def attempt(name):
        calls.append(name)
        outcome = outcomes.get(name, {"draftId": name})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    kwargs.setdefault("bedrock_fallback", True)
    kwargs.setdefault("failure_fallback", False)
    result, used, attempts = drafting_engine._run_provider_chain(
        kwargs.pop("primary", "gemini"), attempt, policy=provider_policy.load_policy({}), **kwargs)
    return result, used, attempts, calls


def test_quota_block_falls_back_to_the_next_policy_provider(monkeypatch):
    result, used, attempts, calls = _chain(monkeypatch, {"gemini": "monthly_calls_exceeded"}, {})
    assert used == "deepseek" and calls == ["deepseek"]
    assert attempts == [{"provider": "gemini", "reason": "monthly_calls_exceeded"}]


def test_pre_call_cap_error_falls_back_and_each_provider_is_called_once(monkeypatch):
    cap = MablopError("quota_exceeded", "cap", retryable=False, reason="call_tokens_exceeded")
    _, used, attempts, calls = _chain(monkeypatch, {}, {"gemini": cap, "deepseek": cap})
    assert used == "bedrock" and calls == ["gemini", "deepseek", "bedrock"]
    assert [a["reason"] for a in attempts] == ["call_tokens_exceeded", "call_tokens_exceeded"]


def test_bedrock_fallback_needs_server_authorization(monkeypatch):
    blocked = {"gemini": "daily_calls_exceeded", "deepseek": "provider_unavailable"}
    with pytest.raises(MablopError) as info:
        _chain(monkeypatch, blocked, {}, bedrock_fallback=False)
    assert info.value.code == "quota_exceeded"
    assert info.value.retryable is True and info.value.reason == "multiple"
    assert "bedrock:fallback_not_authorized" in info.value.message


def test_all_providers_blocked_returns_one_standard_error_without_calls(monkeypatch):
    blocked = {name: "monthly_cost_exceeded" for name in provider_policy.PROVIDERS}
    with pytest.raises(MablopError) as info:
        _, _, _, calls = _chain(monkeypatch, blocked, {})
    assert info.value.code == "quota_exceeded" and info.value.status == 429
    assert info.value.retryable is True and info.value.reason == "monthly_cost_exceeded"
    body = json.loads(errors.error_response(info.value)["body"])["error"]
    assert body["retryable"] is True and body["reason"] == "monthly_cost_exceeded"


def test_not_retryable_when_every_block_is_permanent(monkeypatch):
    blocked = {name: "provider_unavailable" for name in provider_policy.PROVIDERS}
    with pytest.raises(MablopError) as info:
        _chain(monkeypatch, blocked, {})
    assert info.value.retryable is False and info.value.reason == "provider_unavailable"


def test_provider_failure_without_opt_in_raises_the_original_error(monkeypatch):
    boom = MablopError("provider_error", "down")
    with pytest.raises(MablopError) as info:
        _chain(monkeypatch, {}, {"gemini": boom})
    assert info.value is boom


def test_provider_failure_with_opt_in_moves_on_and_never_retries(monkeypatch):
    boom = RuntimeError("transport")
    _, used, attempts, calls = _chain(monkeypatch, {}, {"gemini": boom, "deepseek": boom}, failure_fallback=True)
    assert used == "bedrock" and calls == ["gemini", "deepseek", "bedrock"]
    assert [a["reason"] for a in attempts] == ["provider_failed", "provider_failed"]
    with pytest.raises(MablopError) as info:
        _chain(monkeypatch, {}, {n: boom for n in provider_policy.PROVIDERS}, failure_fallback=True)
    assert info.value.code == "provider_error" and info.value.retryable is True


def test_single_blocked_provider_keeps_its_own_error(monkeypatch):
    lite = MablopError("quota_exceeded", "lite quota")
    with pytest.raises(MablopError) as info:
        _chain(monkeypatch, {}, {"bedrock": lite}, primary="bedrock")
    assert info.value is lite


# --- generate_draft wiring -----------------------------------------------------------------------

def test_generate_draft_falls_back_when_the_selected_provider_is_over_quota(monkeypatch):
    used = []
    monkeypatch.setattr(drafting_engine.s3store, "assert_own_image_keys", lambda keys: None)
    monkeypatch.setattr(drafting_engine, "provider_block_reason",
                        lambda name: {"gemini": "monthly_calls_exceeded", "deepseek": "provider_unavailable"}.get(name))
    monkeypatch.setattr(drafting_engine, "_generate_for_request",
                        lambda payload, keys, ctx, tier, name, excluded: used.append(name) or {"draftId": "d"})
    monkeypatch.delenv("MABLOP_PROVIDER_FALLBACK_ORDER", raising=False)
    monkeypatch.delenv("MABLOP_PROVIDER_DEFAULT", raising=False)
    monkeypatch.delenv("MABLOP_PROVIDER_ALLOW_FALLBACK", raising=False)

    result = drafting_engine.generate_draft({"title": "t"}, provider="gemini", bedrock_fallback=True)
    assert used == ["bedrock"]
    assert result["providerFallback"]["from"] == "gemini" and result["providerFallback"]["to"] == "bedrock"

    # A body flag can never grant the Bedrock fallback.
    used.clear()
    with pytest.raises(MablopError) as info:
        drafting_engine.generate_draft({"title": "t", "_bedrockFallbackAuthorized": True}, provider="gemini")
    assert info.value.code == "quota_exceeded" and used == []
