"""Provider_Policy (ai-draft-development-chatbot 5.1; Req 8.1-8.5, 8.8).

Pure, secret-free policy records for the draft AI providers: model, free quota,
pricing reference, region, privacy conditions and stream support, plus a
cost-first default provider and an explicit fallback order. No API key, prompt
or user data ever lives here, so the public view is safe to return or log.
Quota/ledger enforcement is task 5.3; this module only decides *which* providers
may be tried and in what order.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Mapping

from errors import MablopError

POLICY_VERSION = "2025-01"
PROVIDERS = ("gemini", "deepseek", "bedrock")

_DEFAULT_ENV = "MABLOP_PROVIDER_DEFAULT"
_FALLBACK_ENV = "MABLOP_PROVIDER_FALLBACK_ORDER"  # comma separated
_ALLOW_FALLBACK_ENV = "MABLOP_PROVIDER_ALLOW_FALLBACK"
_DEEPSEEK_MODEL_ENV = "MABLOP_DEEPSEEK_DRAFT_MODEL"
_DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"

# Keys that must never appear in a policy record or its public view.
_FORBIDDEN_FIELDS = frozenset({"apikey", "api_key", "key", "secret", "token", "password", "prompt"})


@dataclass(frozen=True)
class ProviderRecord:
    name: str
    model: str
    free_quota: Mapping = field(default_factory=dict)  # {} = no free tier registered
    pricing_ref: str | None = None  # reference to the price table; None = price unregistered
    region: str = ""
    privacy: str = ""  # data-handling condition shown to operators
    stream: bool = False
    enabled: bool = True

    def public(self) -> dict:
        return {
            "model": self.model,
            "freeQuota": dict(self.free_quota),
            "pricingRef": self.pricing_ref,
            "priceStatus": "registered" if self.pricing_ref else "unregistered",
            "region": self.region,
            "privacy": self.privacy,
            "stream": self.stream,
            "enabled": self.enabled,
        }


@dataclass(frozen=True)
class ProviderPolicy:
    default_provider: str
    fallback_order: tuple
    providers: Mapping
    allow_fallback: bool = True
    version: str = POLICY_VERSION

    def __post_init__(self):
        names = (self.default_provider, *self.fallback_order)
        if any(n not in self.providers for n in names):
            raise ValueError("policy references an unknown provider")
        if len(set(self.fallback_order)) != len(self.fallback_order):
            raise ValueError("fallback order must not repeat a provider")
        if self.default_provider in self.fallback_order:
            raise ValueError("default provider must not be in the fallback order")

    def record(self, name: str) -> ProviderRecord:
        try:
            return self.providers[name]
        except KeyError:
            raise MablopError("validation_error", "unknown provider") from None

    def chain(self, primary: str | None = None) -> list:
        """Providers to try, in order: primary, then the explicit fallbacks (each at most once)."""
        first = primary or self.default_provider
        self.record(first)
        order = [first]
        if self.allow_fallback:
            order += [n for n in self.fallback_order if n != first]
        return [n for n in order if self.providers[n].enabled]

    def fallback_after(self, primary: str) -> list:
        """Policy-allowed fallbacks after `primary`; empty when fallback is not allowed."""
        return self.chain(primary)[1:] if self.allow_fallback else []

    def next_providers(self, primary: str) -> list:
        """Enabled fallbacks after `primary` in policy order (default, then fallback_order).

        Never returns an earlier provider or `primary` itself; empty when fallback is not allowed.
        """
        if not self.allow_fallback:
            return []
        order = [self.default_provider, *self.fallback_order]
        if primary not in order:
            return []
        return [n for n in order[order.index(primary) + 1:] if self.providers[n].enabled]

    def resolve_default(self, is_available: Callable[[str], bool]) -> str:
        """Cost-first default: the first policy provider that is currently usable.

        Falls back to the last provider in the chain (Bedrock by default) so a
        request never fails just because the cheaper providers are not set up.
        """
        order = [self.default_provider, *self.fallback_order]
        for name in order:
            if self.providers[name].enabled and is_available(name):
                return name
        return order[-1]

    def public(self) -> dict:
        """Secret-free view for comparison by operators."""
        return {
            "version": self.version,
            "defaultProvider": self.default_provider,
            "fallbackOrder": list(self.fallback_order),
            "allowFallback": self.allow_fallback,
            "providers": {n: r.public() for n, r in self.providers.items()},
        }


def default_records() -> dict:
    """Comparable records for Gemini, DeepSeek and Bedrock. Figures are references, not prices."""
    import bedrock
    import drafting_engine
    import gemini_policy

    return {
        "gemini": ProviderRecord(
            "gemini", gemini_policy.draft_model(),
            free_quota={"tier": "free", "limits": "see pricingRef"},
            pricing_ref="https://ai.google.dev/gemini-api/docs/pricing",
            region="global", stream=True,
            privacy="free tier input may be used to improve products; paid tier is not",
        ),
        "deepseek": ProviderRecord(
            "deepseek", os.environ.get(_DEEPSEEK_MODEL_ENV) or _DEFAULT_DEEPSEEK_MODEL,
            free_quota={},
            pricing_ref="https://api-docs.deepseek.com/quick_start/pricing",
            region="cn", stream=True,
            privacy="requests are processed outside AWS and outside the US/EU; optional, off by default",
        ),
        "bedrock": ProviderRecord(
            "bedrock", drafting_engine._text_model(),
            free_quota={},
            pricing_ref="https://aws.amazon.com/bedrock/pricing/",
            region=os.environ.get("MABLOP_BEDROCK_REGION", "us-east-1"), stream=False,
            privacy="stays in the AWS account; not used for model training",
        ),
    }


def load_policy(env: Mapping | None = None) -> ProviderPolicy:
    """Build the active policy. Cost-first default: gemini -> deepseek -> bedrock.

    MABLOP_PROVIDER_DEFAULT / MABLOP_PROVIDER_FALLBACK_ORDER override the order;
    MABLOP_PROVIDER_ALLOW_FALLBACK=false disables fallback entirely.
    """
    env = os.environ if env is None else env
    records = default_records()
    default = (env.get(_DEFAULT_ENV) or "gemini").strip()
    raw_order = env.get(_FALLBACK_ENV)
    order = [p.strip() for p in raw_order.split(",") if p.strip()] if raw_order else ["deepseek", "bedrock"]
    order = [p for p in dict.fromkeys(order) if p != default]
    allow = str(env.get(_ALLOW_FALLBACK_ENV, "true")).lower() != "false"
    try:
        return ProviderPolicy(default, tuple(order), records, allow)
    except ValueError:
        raise MablopError("configuration_error", "provider policy is invalid") from None


def select_default_provider(is_available: Callable[[str], bool], policy: ProviderPolicy | None = None) -> str:
    """Provider used when the user did not choose one (Req 8.3)."""
    return (policy or load_policy()).resolve_default(is_available)


# --- quota / cost caps (task 5.2; Req 8.2-8.7) -------------------------------------------------

QUOTA_FIELDS = ("dailyCalls", "monthlyCalls", "dailyTokens", "monthlyTokens", "monthlyUsd", "callTokens")
_QUOTA_ENV_SUFFIX = {
    "dailyCalls": "DAILY_CALLS", "monthlyCalls": "MONTHLY_CALLS", "dailyTokens": "DAILY_TOKENS",
    "monthlyTokens": "MONTHLY_TOKENS", "monthlyUsd": "MONTHLY_USD", "callTokens": "CALL_TOKENS",
}
_DEFAULT_GEMINI_MONTHLY_CALLS = 20  # keeps the earlier MABLOP_GEMINI_MONTHLY_LIMIT behavior


def quota_limits(provider: str, env: Mapping | None = None) -> dict:
    """Per-user caps for one provider; None means no cap.

    Read from MABLOP_QUOTA_<PROVIDER>_<DAILY_CALLS|MONTHLY_CALLS|DAILY_TOKENS|MONTHLY_TOKENS|
    MONTHLY_USD|CALL_TOKENS>. Gemini's monthly call cap also honors MABLOP_GEMINI_MONTHLY_LIMIT
    (default 20). Unreadable or negative values mean no cap.
    """
    env = os.environ if env is None else env
    limits = {}
    for name in QUOTA_FIELDS:
        raw = env.get(f"MABLOP_QUOTA_{provider.upper()}_{_QUOTA_ENV_SUFFIX[name]}")
        if raw is None and provider == "gemini" and name == "monthlyCalls":
            raw = env.get("MABLOP_GEMINI_MONTHLY_LIMIT", str(_DEFAULT_GEMINI_MONTHLY_CALLS))
        try:
            value = float(raw) if name == "monthlyUsd" else int(raw)
        except (TypeError, ValueError):
            value = None
        limits[name] = value if value is not None and value >= 0 else None
    return limits


# Block reason -> whether the caller may retry later (daily/monthly windows reset).
BLOCK_REASONS = {
    "daily_calls_exceeded": True,
    "monthly_calls_exceeded": True,
    "daily_tokens_exceeded": True,
    "monthly_tokens_exceeded": True,
    "monthly_cost_exceeded": True,
    "call_tokens_exceeded": False,
    "price_unregistered": False,  # a cost cap cannot be checked without a registered price
    "provider_unavailable": False,
    "provider_failed": True,
    "fallback_not_authorized": False,
    "quota_exceeded": True,  # e.g. the monthly lite-tier draft quota; resets next month
}


def blocked_error(attempts: list) -> MablopError:
    """Standard error when no provider could serve the request; nothing is retried afterwards.

    `attempts` is a list of {"provider", "reason"}. The error carries `retryable` and a policy reason.
    """
    reasons = [a["reason"] for a in attempts] or ["provider_unavailable"]
    retryable = any(BLOCK_REASONS.get(r, False) for r in reasons)
    code = "provider_error" if "provider_failed" in reasons else "quota_exceeded"
    detail = ", ".join(f"{a['provider']}:{a['reason']}" for a in attempts) or "no provider"
    return MablopError(code, f"All draft providers are blocked by policy ({detail})",
                       retryable=retryable, reason=reasons[0] if len(set(reasons)) == 1 else "multiple")
