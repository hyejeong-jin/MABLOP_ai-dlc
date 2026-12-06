"""Property 8 (task 5.3): provider policy never exceeds quota/cost caps or fallback order.

Feature: ai-draft-development-chatbot, Property 8: provider policy는 quota와 fallback 순서를 넘지 않는다

Uses the real ``drafting_engine._run_provider_chain``, ``provider_policy`` and ``usage_meter``
(moto S3 ledger) with fake provider attempts. No real provider or AWS call.

**Validates: Requirements 8.2, 8.3, 8.4, 8.5, 8.6, 9.1**
"""
import itertools
import os
from unittest import mock

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

import drafting_engine
import provider_policy
import usage_meter
import user_scope
from errors import MablopError

PROVIDERS = ("gemini", "deepseek", "bedrock")
IN_TOKENS, OUT_TOKENS = 20, 10  # tokens one successful fake call consumes
_counter = itertools.count(1)

_cap = st.fixed_dictionaries({
    "dailyCalls": st.one_of(st.none(), st.integers(0, 4)),
    "monthlyCalls": st.one_of(st.none(), st.integers(0, 4)),
    "dailyTokens": st.one_of(st.none(), st.integers(0, 300)),
    "monthlyTokens": st.one_of(st.none(), st.integers(0, 300)),
    "callTokens": st.one_of(st.none(), st.integers(0, 40)),
    "monthlyUsd": st.sampled_from([None, 0.0, 1.0]),
})
# Tokens are seeded through ledger rows, so zero prior calls means zero prior tokens.
_prior = st.fixed_dictionaries({"calls": st.integers(0, 4), "tokens": st.integers(0, 60)}).map(
    lambda p: {"calls": p["calls"], "tokens": p["tokens"] if p["calls"] else 0})
_outcome = st.sampled_from(["ok", "fail", "cap_error"])

_scenario = st.fixed_dictionaries({
    "order": st.permutations(PROVIDERS),
    "allow": st.booleans(),
    "primary_index": st.integers(0, 2),
    "caps": st.fixed_dictionaries({p: _cap for p in PROVIDERS}),
    "prior": st.fixed_dictionaries({p: _prior for p in PROVIDERS}),
    "outcome": st.fixed_dictionaries({p: _outcome for p in PROVIDERS}),
    "bedrock_fallback": st.booleans(),
    "failure_fallback": st.booleans(),
})


def _env_for(caps) -> dict:
    env = {}
    for provider, limits in caps.items():
        suffix = {"dailyCalls": "DAILY_CALLS", "monthlyCalls": "MONTHLY_CALLS",
                  "dailyTokens": "DAILY_TOKENS", "monthlyTokens": "MONTHLY_TOKENS",
                  "callTokens": "CALL_TOKENS", "monthlyUsd": "MONTHLY_USD"}
        for name, value in limits.items():
            var = f"MABLOP_QUOTA_{provider.upper()}_{suffix[name]}"
            if value is not None:
                env[var] = str(value)
            elif provider == "gemini" and name == "monthlyCalls":
                env[var] = "none"  # unreadable value = no cap (avoids the legacy default of 20)
    return env


def _model(name: str) -> str:
    return drafting_engine._provider_model(name)


def _blocked_before_call(name, caps, prior) -> bool:
    """Independent oracle for provider_block_reason (estimated tokens are 0 before the call)."""
    c, p = caps[name], prior[name]
    calls, tokens = p["calls"], p["tokens"]  # one prior ledger row; daily == monthly (same day)
    if c["dailyCalls"] is not None and calls + 1 > c["dailyCalls"]:
        return True
    if c["monthlyCalls"] is not None and calls + 1 > c["monthlyCalls"]:
        return True
    if c["dailyTokens"] is not None and tokens > c["dailyTokens"]:
        return True
    if c["monthlyTokens"] is not None and tokens > c["monthlyTokens"]:
        return True
    if c["callTokens"] is not None and 0 > c["callTokens"]:
        return True
    if c["monthlyUsd"] is not None:
        if usage_meter._price_for(_model(name)) is None:
            return True
        if c["monthlyUsd"] <= 0.0:  # nothing may be spent; registered bedrock usage here is far below $1
            return True
    return False


def _blocked_at_call(name, caps, prior) -> bool:
    """Oracle for the pre-call check inside the attempt (real estimated tokens)."""
    c, p = caps[name], prior[name]
    est = IN_TOKENS
    if c["callTokens"] is not None and est > c["callTokens"]:
        return True
    if c["dailyTokens"] is not None and p["tokens"] + est > c["dailyTokens"]:
        return True
    if c["monthlyTokens"] is not None and p["tokens"] + est > c["monthlyTokens"]:
        return True
    return False


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(_scenario)
def test_provider_chain_respects_caps_order_and_single_attempt(s3_bucket, scenario):
    # Feature: ai-draft-development-chatbot, Property 8: provider policy는 quota와 fallback 순서를 넘지 않는다
    order = list(scenario["order"])
    caps, prior = scenario["caps"], scenario["prior"]
    env = _env_for(caps)
    env.update({"MABLOP_PROVIDER_DEFAULT": order[0], "MABLOP_PROVIDER_FALLBACK_ORDER": ",".join(order[1:]),
                "MABLOP_PROVIDER_ALLOW_FALLBACK": "true" if scenario["allow"] else "false"})
    primary = order[scenario["primary_index"]]
    user_id = f"u_{next(_counter):016x}"

    with mock.patch.dict(os.environ, env), user_scope.bind(user_id):
        policy = provider_policy.load_policy()
        for name in PROVIDERS:  # seed the ledger: prior calls (one row) and their tokens
            for i in range(prior[name]["calls"]):
                tokens = prior[name]["tokens"] if i == 0 else 0
                usage_meter.record_provider_call(name, _model(name), input_tokens=tokens)

        with mock.patch.object(drafting_engine, "provider_available",
                               lambda n: usage_meter.check_provider_quota(n, _model(n)) is None):
            calls = []

            def attempt(name):
                calls.append(name)
                reason = usage_meter.check_provider_quota(name, _model(name), estimated_tokens=IN_TOKENS)
                outcome = scenario["outcome"][name]
                if reason:  # same pre-call cap check as generate_from_prompt
                    raise MablopError("quota_exceeded", "cap", retryable=False, reason=reason)
                if outcome == "cap_error":
                    raise MablopError("quota_exceeded", "cap", retryable=False, reason="call_tokens_exceeded")
                if outcome == "fail":
                    usage_meter.record_provider_call(name, _model(name), failed=True)
                    raise MablopError("provider_error", "boom", retryable=True)
                usage_meter.record_provider_call(name, _model(name), input_tokens=IN_TOKENS, output_tokens=OUT_TOKENS)
                return {"provider": name}

            error = None
            result = None
            try:
                result, used, attempts = drafting_engine._run_provider_chain(
                    primary, attempt, bedrock_fallback=scenario["bedrock_fallback"],
                    failure_fallback=scenario["failure_fallback"], policy=policy)
            except MablopError as err:
                error = err

        # --- expected walk along the policy order -------------------------------------------
        full_order = [policy.default_provider, *policy.fallback_order]
        candidates = full_order[full_order.index(primary):] if scenario["allow"] else [primary]
        expected_calls, expected_result, expected_error = [], None, True
        for index, name in enumerate(candidates):
            if index > 0 and name == "bedrock" and not scenario["bedrock_fallback"]:
                continue
            if _blocked_before_call(name, caps, prior):
                continue
            expected_calls.append(name)
            if _blocked_at_call(name, caps, prior) or scenario["outcome"][name] == "cap_error":
                continue
            if scenario["outcome"][name] == "ok":
                expected_result, expected_error = name, False
                break
            if not scenario["failure_fallback"]:
                break

        # fallback order: calls follow the policy order, start at primary, one call per provider
        assert calls == expected_calls
        assert len(calls) == len(set(calls))
        assert all(full_order.index(a) < full_order.index(b) for a, b in zip(calls, calls[1:]))
        assert not calls or calls[0] == primary or full_order.index(calls[0]) > full_order.index(primary)
        if not scenario["allow"]:
            assert set(calls) <= {primary}
        if expected_error:
            assert error is not None and result is None
        else:
            assert error is None and result == {"provider": expected_result} and used == expected_result

        # all providers blocked: nothing was called at all
        if all(_blocked_before_call(n, caps, prior) or (n == "bedrock" and n != primary and not scenario["bedrock_fallback"])
               for n in candidates):
            assert calls == []
            assert error is not None and error.code in ("quota_exceeded", "provider_error")

        # --- ledger never exceeds the caps (calls, tokens) -----------------------------------
        found = usage_meter.s3store.read_json_optional(usage_meter._key(usage_meter._month(__import__("time").time())))
        doc = found[0] if found else {}
        now_s = __import__("time").time()
        for name in PROVIDERS:
            usage = usage_meter.provider_usage(doc, name, now_s)
            c, p = caps[name], prior[name]
            for field, ledger_value, prior_value in (
                ("dailyCalls", usage["dailyCalls"], p["calls"]),
                ("monthlyCalls", usage["monthlyCalls"], p["calls"]),
                ("dailyTokens", usage["dailyTokens"], p["tokens"]),
                ("monthlyTokens", usage["monthlyTokens"], p["tokens"]),
            ):
                if c[field] is not None:
                    assert ledger_value <= max(c[field], prior_value), (name, field)
            assert usage["dailyCalls"] <= p["calls"] + 1  # at most one new call per provider
            assert usage["monthlyCalls"] <= p["calls"] + 1


def test_all_providers_blocked_makes_no_call_and_raises_standard_error(s3_bucket):
    policy = provider_policy.load_policy({})
    calls = []
    with mock.patch.object(drafting_engine, "provider_block_reason", lambda n: "daily_calls_exceeded"):
        with pytest.raises(MablopError) as info:
            drafting_engine._run_provider_chain("gemini", lambda n: calls.append(n), bedrock_fallback=True,
                                                failure_fallback=True, policy=policy)
    assert calls == [] and info.value.code == "quota_exceeded" and info.value.retryable is True
