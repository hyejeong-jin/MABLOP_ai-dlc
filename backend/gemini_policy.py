"""Server-side policy and validation for the administrator Gemini key boundary.

This module deliberately exposes metadata only.  A provider integration must obtain
an opaque secret-store handle from :mod:`gemini_key_store`; it must never put the key
in a request, source record, audit event, or response.
"""
from __future__ import annotations

import re
from typing import Any

from errors import MablopError

GEMINI_KEY_ACTIONS = frozenset(
    {
        "admin-gemini-key-status",
        "admin-gemini-key-register",
        "admin-gemini-key-rotate",
        "admin-gemini-key-disable",
    }
)
GEMINI_KEY_STATUS = frozenset({"active", "disabled"})
# Gemini API keys are currently AIza-prefixed opaque identifiers.  The minimum is
# intentionally lower than the live format so test fakes can use the same policy
# without accepting arbitrary whitespace or serialized objects.
_MIN_KEY_LENGTH = 20
# AI Studio now issues "AQ." authentication keys; legacy "AIza" keys are still accepted.
_KEY_RE = re.compile(r"^(?:AIza[A-Za-z0-9_-]{16,}|AQ\.[A-Za-z0-9_-]{16,})$")


def validate_key(value: Any) -> str:
    """Validate a key at the secret boundary without retaining it in an error."""
    if not isinstance(value, str) or len(value) < _MIN_KEY_LENGTH or not _KEY_RE.fullmatch(value):
        raise MablopError("validation_error", "Gemini API key 형식이 올바르지 않습니다.")
    return value


def validate_action_payload(action: str, body: dict[str, Any]) -> dict[str, Any]:
    """Validate action-specific fields and return only non-secret routing data."""
    if not isinstance(body, dict):
        raise MablopError("validation_error", "요청 형식이 올바르지 않습니다.")
    if action in {"admin-gemini-key-register", "admin-gemini-key-rotate"}:
        # Accept the documented field and one explicit compatibility alias, but do
        # not echo either value in any returned structure.
        raw = body.get("apiKey", body.get("key"))
        validate_key(raw)
        return {"hasKey": True}
    if action in {"admin-gemini-key-status", "admin-gemini-key-disable"}:
        return {}
    raise MablopError("bad_request", "unknown Gemini key action")


# "own" = the member's own API key and model (user_provider_keys); the member's account pays.
DRAFT_PROVIDERS = frozenset({"bedrock", "gemini", "deepseek", "own"})
# gemini-2.0/2.5-flash are no longer served to new keys. Flash-Lite is the cheapest current model
# and answered a full draft prompt in ~6s, while the larger Flash alias took 170s+ (2026-12 test).
_DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"


def draft_model() -> str:
    """Return the configured Gemini draft model without exposing a secret."""
    import os
    return os.environ.get("MABLOP_GEMINI_DRAFT_MODEL") or _DEFAULT_GEMINI_MODEL


def validate_draft_provider(value: Any) -> str:
    """Validate the optional public draft provider selector."""
    if value is None or value == "":
        return "bedrock"
    if value not in DRAFT_PROVIDERS:
        raise MablopError("validation_error", "draftProvider must be bedrock, gemini, deepseek or own")
    return value


def gemini_draft_policy() -> dict:
    """Return non-secret policy state used at the Gemini provider boundary."""
    import gemini_key_store
    import usage_meter
    import provider_policy
    metadata = gemini_key_store.status()
    model = draft_model()
    limits = provider_policy.quota_limits("gemini")
    reason = usage_meter.check_provider_quota("gemini", model, limits=limits)
    return {
        "enabled": metadata.get("status") == "active",
        "model": model,
        # maxRequests: provider calls per draft request (no retry loop); quota: per-user caps.
        "budget": {"maxRequests": 1, "maxEstimatedUsd": limits.get("monthlyUsd"),
                    "quota": limits, "available": reason is None, "reason": reason},
    }


def fallback_allowed(requested: Any, *, policy: bool | None = None) -> bool:
    """Require both the request opt-in and server policy before falling back after a *failed* call.

    Quota/unavailability blocks fall back automatically along Provider_Policy (task 5.2); a
    provider error only falls back when this returns True.
    """
    import os
    configured = policy if policy is not None else os.environ.get("MABLOP_ALLOW_GEMINI_BEDROCK_FALLBACK", "false").lower() == "true"
    return requested is True and configured
