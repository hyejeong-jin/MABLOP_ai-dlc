"""Provider/model usage-ledger aggregation tests for task 7.1 and 7.2."""
import pytest

import admin_usage


def test_aggregate_keeps_unregistered_usage_out_of_priced_total():
    result = admin_usage.aggregate_usage({
        "usageLedger": {
            "bedrock:claude-sonnet-4-5": {
                "provider": "bedrock", "modelId": "claude-sonnet-4-5",
                "calls": 2, "inputTokens": 1000, "outputTokens": 100,
                "cacheHits": 1, "failedCalls": 0, "pricingStatus": "registered",
                "estimatedUsd": 0.0045, "currency": "USD",
            },
            "gemini:gemini-free": {
                "provider": "gemini", "modelId": "gemini-free",
                "calls": 1, "inputTokens": 10, "outputTokens": 5,
                "cacheHits": 0, "failedCalls": 1, "pricingStatus": "unregistered",
                "estimatedUsd": None, "currency": "USD",
                "pricingNote": "No registered price",
            },
        }
    })
    assert result["pricedTotalUsd"] == 0.0045
    assert len(result["unpricedUsage"]) == 1
    assert result["unpricedUsage"][0]["estimatedUsd"] is None
    assert result["failedCalls"] == 1


def test_legacy_usage_blocks_are_read_without_rewriting_them():
    result = admin_usage.aggregate_usage({
        "models": {"amazon.titan-embed-text-v2:0": {"calls": 1, "inputTokens": 20, "outputTokens": 0, "priced": True}},
        "draftsByProvider": {"gemini:gemini-test": {
            "provider": "gemini", "modelId": "gemini-test", "calls": 1,
            "inputTokens": 3, "outputTokens": 4, "cacheHits": 1,
            "failedCalls": 0, "pricingStatus": "unregistered", "estimatedUsd": None,
        }},
    })
    keys = {(row["provider"], row["modelId"]) for row in result["rows"]}
    assert ("bedrock", "amazon.titan-embed-text-v2:0") in keys
    assert ("gemini", "gemini-test") in keys


def test_admin_cost_summary_reads_indexed_users_and_separates_unpriced(monkeypatch):
    user_id = "u_0123456789abcdef"
    document = {
        "usageLedger": {
            "gemini:free": {
                "provider": "gemini", "modelId": "free", "calls": 2,
                "inputTokens": 10, "outputTokens": 5, "pricingStatus": "unregistered",
                "estimatedUsd": None, "prompt": "must not be returned",
            },
            "bedrock:claude-haiku-4-5": {
                "provider": "bedrock", "modelId": "claude-haiku-4-5", "calls": 1,
                "inputTokens": 20, "outputTokens": 4, "pricingStatus": "registered",
                "estimatedUsd": 0.00008,
            },
        }
    }
    monkeypatch.setattr(admin_usage.s3store, "user_key", lambda relative, uid: f"users/{uid}/{relative}")
    monkeypatch.setattr(admin_usage.s3store, "read_json_optional", lambda key: (document, "etag") if key.endswith("usage-2026-10.json") else None)

    result = admin_usage.admin_cost_summary("2026-10", [{"userId": user_id, "loginId": "admin1", "role": "member"}])

    assert result["empty"] is False
    assert result["totals"]["calls"] == 3
    assert result["totals"]["pricedTotalUsd"] == 0.00008
    assert result["unpricedTotals"]["calls"] == 2
    assert result["users"][0]["loginId"] == "admin1"
    assert all("prompt" not in row for row in result["users"][0]["rows"])


def test_admin_cost_summary_ignores_body_identity_and_marks_missing_month_empty(monkeypatch):
    requested = []
    monkeypatch.setattr(admin_usage.s3store, "user_key", lambda relative, uid: requested.append(uid) or f"users/{uid}/{relative}")
    monkeypatch.setattr(admin_usage.s3store, "read_json_optional", lambda key: None)
    records = [{"userId": "u_0123456789abcdef", "loginId": "member1", "role": "member"}]

    result = admin_usage.admin_cost_summary("2026-11", records)

    assert requested == ["u_0123456789abcdef"]
    assert result["empty"] is True
    assert result["users"][0]["empty"] is True
    assert result["users"][0]["totals"]["calls"] == 0


@pytest.mark.parametrize("month", ["2026-1", "2026-13", "202610", "not-a-month", None])
def test_admin_cost_summary_rejects_invalid_month(month):
    with pytest.raises(Exception) as exc:
        admin_usage.admin_cost_summary(month, [])
    assert getattr(exc.value, "code", None) == "validation_error"
