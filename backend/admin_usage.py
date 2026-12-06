"""Provider/model usage-ledger normalization and aggregation helpers.

The helpers operate on already scoped monthly usage documents. They never read
prompts, source text, keys, or draft content and do not rewrite historical rows.
"""
from __future__ import annotations

import re

from collections import defaultdict
from typing import Any, Iterable, Mapping

import s3store
from errors import MablopError

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def _number(value: Any, integer: bool = True):
    try:
        return int(value or 0) if integer else float(value or 0)
    except (TypeError, ValueError):
        return 0 if integer else 0.0


def _row(provider: str, model: str, value: Mapping[str, Any], *, default_status: str = "unregistered") -> dict:
    status = value.get("pricingStatus") or default_status
    estimated = value.get("estimatedUsd")
    if status == "unregistered":
        estimated = None
    elif estimated is not None:
        estimated = float(estimated)
    return {
        "provider": provider,
        "modelId": model,
        "calls": _number(value.get("calls")),
        "inputTokens": _number(value.get("inputTokens")),
        "outputTokens": _number(value.get("outputTokens")),
        "cacheHits": _number(value.get("cacheHits")),
        "failedCalls": _number(value.get("failedCalls")),
        "pricingStatus": status,
        "estimatedUsd": estimated,
        "currency": value.get("currency") or "USD",
        "pricingNote": value.get("pricingNote"),
    }


def _legacy_bedrock_value(model: str, value: Mapping[str, Any]) -> dict:
    """Price a legacy token-only Bedrock row from the registered price table, read-only.

    Legacy rows carry no cost; a model with no registered price stays unregistered
    rather than being counted as zero.
    """
    result = dict(value)
    if result.get("pricingStatus") or result.get("estimatedUsd") is not None:
        return result
    try:
        import usage_meter
        price = usage_meter._price_for(model)
    except Exception:  # noqa: BLE001 - pricing lookup must not break the summary
        price = None
    if price is None:
        result["pricingStatus"] = "unregistered"
        result["estimatedUsd"] = None
        return result
    tin, tout = _number(result.get("inputTokens")), _number(result.get("outputTokens"))
    result["pricingStatus"] = "registered"
    result["estimatedUsd"] = round((tin * price["input"] + tout * price["output"]) / 1_000_000, 6)
    return result


def ledger_rows(document: Mapping[str, Any] | None) -> list[dict]:
    """Read the new ledger and legacy usage blocks without duplicating rows."""
    document = document if isinstance(document, Mapping) else {}
    rows: dict[tuple[str, str], dict] = {}
    canonical = document.get("usageLedger") or {}
    if isinstance(canonical, Mapping):
        values = canonical.values()
        for value in values:
            if isinstance(value, Mapping):
                provider = str(value.get("provider") or "unknown")
                model = str(value.get("modelId") or "unknown")
                rows[(provider, model)] = _row(provider, model, value)

    # Legacy blocks are only used when no canonical row exists for that key.
    for model, value in (document.get("models") or {}).items():
        if isinstance(value, Mapping) and ("bedrock", str(model)) not in rows:
            value = _legacy_bedrock_value(str(model), value)
            rows[("bedrock", str(model))] = _row("bedrock", str(model), value,
                default_status="registered" if value.get("priced") is not False else "unregistered")
    for block_name, default_provider in (("researchByProvider", "research"), ("draftsByProvider", "unknown")):
        block = document.get(block_name) or {}
        if not isinstance(block, Mapping):
            continue
        for key, value in block.items():
            if not isinstance(value, Mapping):
                continue
            provider = str(value.get("provider") or default_provider)
            model = str(value.get("modelId") or (str(key).split(":", 1)[1] if ":" in str(key) else "unknown"))
            if (provider, model) not in rows:
                rows[(provider, model)] = _row(provider, model, value)
    return sorted(rows.values(), key=lambda item: (item["provider"], item["modelId"]))


def feature_rows(document: Mapping[str, Any] | None) -> list[dict]:
    """Per feature/provider/model rows from the additive ``usageByFeature`` block.

    Months recorded before the block existed have no feature rows; their provider/model
    totals stay available through ledger_rows. Unregistered prices keep estimatedUsd None.
    """
    document = document if isinstance(document, Mapping) else {}
    block = document.get("usageByFeature") or {}
    rows = []
    if isinstance(block, Mapping):
        for value in block.values():
            if not isinstance(value, Mapping):
                continue
            row = _row(str(value.get("provider") or "unknown"), str(value.get("modelId") or "unknown"), value)
            row["feature"] = str(value.get("feature") or "unknown")
            rows.append(row)
    return sorted(rows, key=lambda item: (item["feature"], item["provider"], item["modelId"]))


def aggregate_usage(document: Mapping[str, Any] | None) -> dict:
    """Aggregate a monthly document into priced and unpriced totals."""
    rows = ledger_rows(document)
    priced = 0.0
    unpriced: list[dict] = []
    calls = input_tokens = output_tokens = cache_hits = failed_calls = 0
    for row in rows:
        calls += row["calls"]
        input_tokens += row["inputTokens"]
        output_tokens += row["outputTokens"]
        cache_hits += row["cacheHits"]
        failed_calls += row["failedCalls"]
        if row["pricingStatus"] == "registered" and row["estimatedUsd"] is not None:
            priced += row["estimatedUsd"]
        else:
            unpriced.append({**row, "estimatedUsd": None})
    return {
        "rows": rows,
        "pricedTotalUsd": round(priced, 6),
        "unpricedUsage": unpriced,
        "calls": calls,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "cacheHits": cache_hits,
        "failedCalls": failed_calls,
        "currency": "USD",
    }


def _totals(rows: Iterable[Mapping[str, Any]]) -> dict:
    """Return aggregate counters without exposing ledger/document contents."""
    rows = list(rows)
    priced = sum(
        float(row.get("estimatedUsd") or 0)
        for row in rows
        if row.get("pricingStatus") == "registered" and row.get("estimatedUsd") is not None
    )
    return {
        "calls": sum(_number(row.get("calls")) for row in rows),
        "inputTokens": sum(_number(row.get("inputTokens")) for row in rows),
        "outputTokens": sum(_number(row.get("outputTokens")) for row in rows),
        "cacheHits": sum(_number(row.get("cacheHits")) for row in rows),
        "failedCalls": sum(_number(row.get("failedCalls")) for row in rows),
        "pricedTotalUsd": round(priced, 6),
        "currency": "USD",
    }


def _unpriced_totals(rows: Iterable[Mapping[str, Any]]) -> dict:
    """Summarize unregistered rows separately so they are never priced as zero."""
    rows = [row for row in rows if row.get("pricingStatus") != "registered" or row.get("estimatedUsd") is None]
    return {**_totals(rows), "rows": rows}


def _validate_month(month: Any) -> str:
    if not isinstance(month, str) or _MONTH_RE.fullmatch(month) is None:
        raise MablopError("validation_error", "month must be in YYYY-MM format")
    return month


def admin_cost_summary(month: str, user_records: Iterable[Mapping[str, Any]] | None = None) -> dict:
    """Build the administrator's scoped monthly cost summary.

    User records come from the account index, never from request data. Each
    record's userId is used only to construct that user's metadata key. Ledger
    rows contain counters and pricing metadata only; prompts, source text,
    keys, and drafts are not read or returned.
    """
    month = _validate_month(month)
    if user_records is None:
        import auth_store
        user_records = auth_store.list_users()

    users = []
    all_rows = []
    for record in user_records or []:
        if not isinstance(record, Mapping):
            continue
        user_id = record.get("userId")
        if not isinstance(user_id, str):
            continue
        found = s3store.read_json_optional(s3store.user_key(f"metadata/usage-{month}.json", user_id))
        document = found[0] if found is not None else {}
        aggregate = aggregate_usage(document)
        rows = aggregate["rows"]
        unpriced = aggregate["unpricedUsage"]
        users.append({
            "userId": user_id,
            "loginId": record.get("loginId"),
            "role": record.get("role"),
            "rows": rows,
            "totals": {key: value for key, value in aggregate.items() if key not in {"rows", "unpricedUsage"}},
            "unpricedUsage": unpriced,
            "empty": not bool(rows),
        })
        all_rows.extend(rows)

    unpriced_rows = [row for row in all_rows if row.get("pricingStatus") != "registered" or row.get("estimatedUsd") is None]
    return {
        "month": month,
        "users": users,
        "totals": _totals(all_rows),
        "unpricedTotals": _unpriced_totals(unpriced_rows),
        "currency": "USD",
        "empty": not bool(all_rows),
    }


# Explicit aliases make the helper convenient for admin API work and tests.
aggregate = aggregate_usage
normalize_ledger = ledger_rows

__all__ = ["ledger_rows", "feature_rows", "aggregate_usage", "aggregate", "normalize_ledger", "admin_cost_summary"]
