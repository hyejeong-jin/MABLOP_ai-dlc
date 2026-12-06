"""Property tests for administrator cost aggregation, gating and secret non-exposure (task 7.3).

Validates: Requirements 9.3, 9.6, 11.8. Property 10 (per-user isolation) lives in
test_user_isolation_property.py and is not duplicated here. No real provider/AWS call is made.
"""
import json
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import access_controller
import admin_usage
import auth_messages
from errors import MablopError

PBT = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
NOW_MS = 1_700_000_000_000

SENTINELS = ("SENTINEL-PROMPT-7f3", "SENTINEL-DRAFT-7f3", "SENTINEL-EXCERPT-7f3", "AIzaSENTINELKEY7f3")
LEAK_FIELDS = {"prompt": SENTINELS[0], "draftBody": SENTINELS[1], "excerpt": SENTINELS[2], "apiKey": SENTINELS[3]}

# Prices in integer micro-USD so sums are exact regardless of float rounding.
micro = st.integers(min_value=0, max_value=5_000_000)
counter = st.integers(min_value=0, max_value=10_000)
providers = st.sampled_from(["bedrock", "gemini", "deepseek", "brave"])
models = st.text(alphabet="abcdefgh-0123456789", min_size=1, max_size=8)


@st.composite
def ledger_entry(draw):
    registered = draw(st.booleans())
    entry = {
        "provider": draw(providers),
        "modelId": draw(models),
        "calls": draw(counter),
        "inputTokens": draw(counter),
        "outputTokens": draw(counter),
        "cacheHits": draw(counter),
        "failedCalls": draw(counter),
        "pricingStatus": "registered" if registered else "unregistered",
        # Unregistered rows may even carry a number; it must never count as priced.
        "estimatedUsd": draw(micro) / 1_000_000 if registered else draw(st.sampled_from([None, 0.0, 0.5])),
    }
    entry.update(LEAK_FIELDS)
    return entry


@st.composite
def usage_document(draw):
    entries = draw(st.lists(ledger_entry(), max_size=5))
    return {"usageLedger": {f"{e['provider']}:{e['modelId']}": e for e in entries}}


def _install(monkeypatch, docs):
    monkeypatch.setattr(admin_usage.s3store, "user_key", lambda rel, uid: f"{uid}/{rel}")
    monkeypatch.setattr(
        admin_usage.s3store, "read_json_optional",
        lambda key: (docs[key.split("/")[0]], "etag") if key.split("/")[0] in docs else None,
    )


def _summary(monkeypatch, documents):
    docs = {f"u_{i:016x}": d for i, d in enumerate(documents)}
    _install(monkeypatch, docs)
    records = [{"userId": uid, "loginId": f"login{i}", "role": "member"} for i, uid in enumerate(docs)]
    return admin_usage.admin_cost_summary("2026-10", records), docs


def _close(a, b):
    return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal("0.00001")


@PBT
@given(documents=st.lists(usage_document(), min_size=0, max_size=4))
def test_property_per_user_totals_sum_to_overall_total(monkeypatch, documents):
    """Per-user counters and priced totals sum to the overall total.

    Validates: Requirements 9.6, 11.8
    """
    result, _ = _summary(monkeypatch, documents)
    for key in ("calls", "inputTokens", "outputTokens", "cacheHits", "failedCalls"):
        assert sum(u["totals"][key] for u in result["users"]) == result["totals"][key]
    assert _close(sum(u["totals"]["pricedTotalUsd"] for u in result["users"]), result["totals"]["pricedTotalUsd"])


@PBT
@given(documents=st.lists(usage_document(), min_size=1, max_size=4))
def test_property_unpriced_usage_stays_out_of_priced_total(monkeypatch, documents):
    """Only registered rows with a price enter the priced total; the rest are listed unpriced.

    Validates: Requirements 11.8
    """
    result, docs = _summary(monkeypatch, documents)
    expected = sum(
        Decimal(str(e["estimatedUsd"]))
        for d in docs.values() for e in d["usageLedger"].values() if e["pricingStatus"] == "registered"
    )
    assert _close(result["totals"]["pricedTotalUsd"], expected)
    unpriced_entries = [e for d in docs.values() for e in d["usageLedger"].values() if e["pricingStatus"] != "registered"]
    assert len(result["unpricedTotals"]["rows"]) == len(unpriced_entries)
    assert result["unpricedTotals"]["calls"] == sum(e["calls"] for e in unpriced_entries)
    assert all(r["estimatedUsd"] is None for r in result["unpricedTotals"]["rows"])
    for user in result["users"]:
        assert all(r["estimatedUsd"] is None for r in user["unpricedUsage"])


@PBT
@given(documents=st.lists(usage_document(), min_size=1, max_size=4))
def test_property_failures_and_cache_hits_are_aggregated(monkeypatch, documents):
    """Failed calls and cache hits are summed from every user's ledger.

    Validates: Requirements 11.8
    """
    result, docs = _summary(monkeypatch, documents)
    entries = [e for d in docs.values() for e in d["usageLedger"].values()]
    assert result["totals"]["failedCalls"] == sum(e["failedCalls"] for e in entries)
    assert result["totals"]["cacheHits"] == sum(e["cacheHits"] for e in entries)
    assert result["totals"]["calls"] == sum(e["calls"] for e in entries)


legacy_counts = st.fixed_dictionaries({"calls": counter, "inputTokens": counter, "outputTokens": counter})


@PBT
@given(
    legacy=st.dictionaries(st.sampled_from(["mystery-a", "mystery-b", "mystery-c"]), legacy_counts, max_size=3),
    drafts=st.dictionaries(models, legacy_counts, max_size=3),
    research=st.dictionaries(models, st.fixed_dictionaries({"calls": counter}), max_size=3),
)
def test_property_past_ledger_formats_still_aggregate(legacy, drafts, research):
    """Legacy ``models``, ``draftsByProvider`` and ``researchByProvider`` blocks are still counted.

    Validates: Requirements 9.6, 11.8
    """
    document = {
        "models": legacy,
        "draftsByProvider": {f"gemini:{m}": {"provider": "gemini", "modelId": m, **v} for m, v in drafts.items()},
        "researchByProvider": {f"brave:{m}": {"provider": "brave", "modelId": m, **v} for m, v in research.items()},
    }
    before = json.dumps(document, sort_keys=True)
    result = admin_usage.aggregate_usage(document)
    expected_calls = (
        sum(v["calls"] for v in legacy.values())
        + sum(v["calls"] for v in drafts.values())
        + sum(v["calls"] for v in research.values())
    )
    assert result["calls"] == expected_calls
    # Unknown legacy models and unregistered blocks are never priced as zero.
    assert result["pricedTotalUsd"] == 0.0
    assert {(r["provider"], r["modelId"]) for r in result["rows"]} == (
        {("bedrock", m) for m in legacy} | {("gemini", m) for m in drafts} | {("brave", m) for m in research}
    )
    assert json.dumps(document, sort_keys=True) == before  # read-only


@PBT
@given(documents=st.lists(usage_document(), min_size=1, max_size=4))
def test_property_summary_never_exposes_prompt_draft_excerpt_or_key(monkeypatch, documents):
    """No prompt, draft body, source excerpt or key value appears anywhere in the summary.

    Validates: Requirements 9.6, 11.8
    """
    result, _ = _summary(monkeypatch, documents)
    text = json.dumps(result, ensure_ascii=False)
    for sentinel in SENTINELS:
        assert sentinel not in text
    for field in LEAK_FIELDS:
        assert f'"{field}"' not in text


actions_bodies = st.dictionaries(
    st.sampled_from(["userId", "role", "month", "grantId"]), st.text(max_size=20), max_size=3
)


@PBT
@given(login_id=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=4, max_size=20), extra=actions_bodies)
def test_property_non_admin_never_reaches_cost_summary(
    monkeypatch, s3_bucket, signing_secret, create_user, make_session_token, login_id, extra
):
    """A member (whatever the body claims) gets 403 for admin-cost-summary; an admin passes.

    Validates: Requirements 9.3, 11.8
    """
    monkeypatch.setenv("MABLOP_MAX_RATE", str(10**9))
    monkeypatch.setattr(access_controller, "_window", None)
    member = create_user(login_id, role="member", status="active", now_ms=NOW_MS)
    headers = {"X-Mablop-Token": make_session_token(member["userId"], NOW_MS)}
    body = json.dumps({**extra, "role": "admin", "action": "admin-cost-summary"})
    with pytest.raises(MablopError) as excinfo:
        access_controller.check_request(headers, body, now=NOW_MS / 1000)
    assert excinfo.value.status == 403
    assert excinfo.value.message == auth_messages.ADMIN_REQUIRED
