"""Injected research-provider adapters and bounded provider plans.

Adapters in this module do not create clients or perform network I/O unless a
caller supplies an injected transport.  Each attempt is converted to the
Info_Source contract so a failed provider never erases successful sources.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

import research


ERROR_UNAVAILABLE = "providerUnavailable"
ERROR_EMPTY = "providerEmptyResponse"
ERROR_AUTH = "providerAuthFailed"
ERROR_QUOTA = "providerQuotaExceeded"
ERROR_NETWORK = "providerNetworkFailed"
ERROR_SCHEMA = "providerSchemaInvalid"

_ERROR_CODES = {ERROR_UNAVAILABLE, ERROR_EMPTY, ERROR_AUTH, ERROR_QUOTA, ERROR_NETWORK, ERROR_SCHEMA}


class ProviderError(RuntimeError):
    """A provider failure with a stable, non-secret error code."""

    def __init__(self, code: str, message: str = "provider request failed", *, retryable: bool | None = None):
        if code not in _ERROR_CODES:
            code = ERROR_UNAVAILABLE
        self.code = code
        self.retryable = retryable if retryable is not None else code in {ERROR_NETWORK, ERROR_QUOTA, ERROR_UNAVAILABLE}
        super().__init__(message)


def _error_code(exc: BaseException) -> str:
    """Classify injected transport errors without exposing credentials."""
    value = getattr(exc, "code", None) or getattr(exc, "error_code", None)
    text = str(value or exc).lower()
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if status in (401, 403) or any(word in text for word in ("auth", "unauthor", "forbidden", "api key", "invalid key")):
        return ERROR_AUTH
    if status == 429 or any(word in text for word in ("quota", "rate limit", "too many")):
        return ERROR_QUOTA
    if any(word in text for word in ("timeout", "network", "connection", "dns", "unreachable")):
        return ERROR_NETWORK
    if isinstance(value, str) and value in _ERROR_CODES:
        return value
    return ERROR_UNAVAILABLE


def _message(exc: BaseException) -> str:
    # Transports must not put their request URL or secret in the normalized error.
    return f"{type(exc).__name__}: provider request failed"


def _response_payload(value: object) -> object:
    if hasattr(value, "json") and callable(value.json):
        value = value.json()
    return value


def _status_error(payload: object) -> None:
    if not isinstance(payload, Mapping):
        return
    status = payload.get("statusCode", payload.get("status"))
    if status in (401, 403):
        raise ProviderError(ERROR_AUTH)
    if status == 429:
        raise ProviderError(ERROR_QUOTA)
    if isinstance(payload.get("error"), Mapping):
        error = payload["error"]
        code = _error_code(type("ResponseError", (), {"code": error.get("code"), "status": status})())
        raise ProviderError(code)


def _results(payload: object) -> list[dict[str, Any]]:
    payload = _response_payload(payload)
    _status_error(payload)
    if isinstance(payload, Mapping) and isinstance(payload.get("results"), list):
        rows = payload["results"]
    elif isinstance(payload, Mapping) and isinstance(payload.get("web"), Mapping) and isinstance(payload["web"].get("results"), list):
        rows = payload["web"]["results"]
    elif isinstance(payload, list):
        rows = payload
    else:
        raise ProviderError(ERROR_SCHEMA, "provider response schema is invalid", retryable=False)
    if not rows:
        raise ProviderError(ERROR_EMPTY, "provider returned no results", retryable=True)
    output = []
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("url"), str) or not row["url"].strip():
            raise ProviderError(ERROR_SCHEMA, "provider result is missing url", retryable=False)
        output.append({"title": str(row.get("title") or row["url"]), "url": row["url"],
                       "description": str(row.get("description") or row.get("snippet") or ""),
                       "excerpt": str(row.get("excerpt") or row.get("description") or row.get("snippet") or "")})
    return output


class ProviderAdapter:
    name = "provider"
    role = "web-search"
    source_type = "web-search"
    model: str | None = None
    endpoint: str | None = None

    def __init__(self, transport: Callable[[str], object] | None = None, *, model: str | None = None, endpoint: str | None = None):
        self.transport = transport
        if model is not None:
            self.model = model
        if endpoint is not None:
            self.endpoint = endpoint

    def request(self, query: str) -> object:
        if self.transport is None:
            raise ProviderError(ERROR_UNAVAILABLE, "provider transport is not configured")
        try:
            return self.transport(query)
        except ProviderError:
            raise
        except Exception as exc:  # injected transport boundary
            raise ProviderError(_error_code(exc), _message(exc)) from None

    def parse(self, payload: object) -> list[dict[str, Any]]:
        return _results(payload)

    def fetch(self, query: str) -> list[dict[str, Any]]:
        return self.parse(self.request(query))


class SerpApiAdapter(ProviderAdapter):
    name, role, source_type = "serpapi", "web-search", "web-search"
    endpoint = "https://serpapi.com/search.json"

    def __init__(self, transport: Callable[[str], object] | None = None, *, overview: bool = False, **kwargs):
        if transport is None:
            import serp_ai_overview
            transport = lambda query: serp_ai_overview.fetch_ai_overview(query)
        self.overview = overview
        super().__init__(transport, **kwargs)
        if overview:
            self.role = "google-ai-overview"
            self.source_type = "google-ai-overview"

    def parse(self, payload: object) -> list[dict[str, Any]]:
        if isinstance(payload, tuple) and len(payload) == 2:
            overview, control = payload
            if control:
                raise ProviderError(ERROR_UNAVAILABLE if control == "serp_provider_unavailable" else ERROR_EMPTY, str(control))
            payload = overview
        if self.overview:
            if not isinstance(payload, Mapping) or not isinstance(payload.get("text"), str) or not payload["text"].strip():
                raise ProviderError(ERROR_EMPTY, "provider returned no overview", retryable=True)
            return [{"title": "Google AI Overview", "url": "https://www.google.com/search", "excerpt": payload["text"], "description": payload["text"]}]
        return _results(payload)


class BraveAdapter(ProviderAdapter):
    name, role, source_type = "brave", "web-search", "web-search"
    endpoint = "https://api.search.brave.com/res/v1/web/search"


class GeminiWebAdapter(ProviderAdapter):
    name, role, source_type = "gemini-web", "web-search", "gemini-web"


class GeminiAiOverviewAdapter(ProviderAdapter):
    name, role, source_type = "gemini-ai-overview", "google-ai-overview", "gemini-ai-overview"

    def parse(self, payload: object) -> list[dict[str, Any]]:
        payload = _response_payload(payload)
        _status_error(payload)
        if not isinstance(payload, Mapping) or not isinstance(payload.get("text"), str) or not payload["text"].strip():
            raise ProviderError(ERROR_EMPTY, "provider returned no overview", retryable=True)
        # URL is optional for Gemini output. The plan will keep this as an
        # unverified provider reference unless a grounding citation is present.
        citation = payload.get("url") or payload.get("providerReference")
        return [{"title": str(payload.get("title") or "Gemini AI Overview"), "url": citation,
                 "providerReference": citation, "excerpt": payload["text"], "description": payload["text"]}]


ADAPTER_TYPES = {
    "serpapi": SerpApiAdapter,
    "brave": BraveAdapter,
    "gemini-web": GeminiWebAdapter,
    "gemini-ai-overview": GeminiAiOverviewAdapter,
}


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    role: str = "web-search"
    enabled: bool = True
    model: str | None = None
    endpoint: str | None = None
    estimatedUsd: float = 0.0

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ProviderSpec":
        name = value.get("name", value.get("provider"))
        if not isinstance(name, str) or name not in ADAPTER_TYPES:
            raise ValueError("provider name is invalid")
        return cls(name=name, role=str(value.get("role") or ("google-ai-overview" if "overview" in name else "web-search")),
                   enabled=value.get("enabled", True) is True,
                   model=value.get("model") if isinstance(value.get("model"), str) else None,
                   endpoint=value.get("endpoint") if isinstance(value.get("endpoint"), str) else None,
                   estimatedUsd=float(value.get("estimatedUsd", value.get("estimatedCostUsd", 0)) or 0))


@dataclass(frozen=True)
class ProviderPlan:
    providers: tuple[ProviderSpec, ...] = field(default_factory=tuple)
    fallback: bool = True

    @classmethod
    def from_mapping(cls, value: object) -> "ProviderPlan":
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            entries, fallback = value.get("providers", value.get("plan", [])), value.get("fallback", True)
        else:
            entries, fallback = value, True
        if not isinstance(entries, list):
            raise ValueError("provider plan must be an array")
        return cls(tuple(ProviderSpec.from_mapping(item) for item in entries if isinstance(item, Mapping)), fallback is True)

    def as_dict(self) -> dict[str, object]:
        return {"fallback": self.fallback, "providers": [spec.__dict__.copy() for spec in self.providers]}

    def enabled(self) -> tuple[ProviderSpec, ...]:
        return tuple(spec for spec in self.providers if spec.enabled)


def execute_provider_plan(query: str, run_id: str, plan: ProviderPlan | Mapping | list | None,
                          adapters: Mapping[str, ProviderAdapter], *, clock=None,
                          cache_get: Callable[[str], Mapping | None] | None = None,
                          cache_put: Callable[[str, Mapping], object] | None = None,
                          cache_key: str | None = None,
                          evaluator: research.CostBudgetEvaluator | None = None,
                          budget: Mapping[str, object] | None = None,
                          model: str | None = None,
                          grounding: object | None = None) -> tuple[list[dict], list[str]]:
    """Execute each role's configured chain once, preserving failed attempts."""
    plan = plan if isinstance(plan, ProviderPlan) else ProviderPlan.from_mapping(plan)
    evaluator = evaluator or research.CostBudgetEvaluator(budget)
    sources: list[dict] = []
    controls: list[str] = []
    # A cache hit is itself auditable and avoids all provider calls.
    if cache_get is not None and cache_key:
        cached = cache_get(cache_key)
        if isinstance(cached, Mapping):
            for row in cached.get("sources", []):
                if isinstance(row, Mapping):
                    item = dict(row)
                    item["provenance"] = dict(item.get("provenance") or {}, cacheHit=True)
                    sources.append(item)
            if sources:
                evaluator.usage["cacheHits"] = int(evaluator.usage.get("cacheHits", 0)) + 1
                return sources, ["cache_hit"]
    evaluator.usage["cacheMisses"] = int(evaluator.usage.get("cacheMisses", 0)) + 1
    succeeded_roles: set[str] = set()
    attempted: set[tuple[str, str]] = set()
    for order, spec in enumerate(plan.enabled(), start=1):
        if spec.role in succeeded_roles and plan.fallback:
            continue
        key = (spec.name, query)
        if key in attempted:
            continue
        attempted.add(key)
        adapter = adapters.get(spec.name)
        fallback = any(previous.role == spec.role for previous in plan.enabled()[:order - 1])
        if fallback and not plan.fallback:
            controls.append("fallback_disabled")
            break
        if not evaluator.start(requests=1, input_chars=len(query), search_calls=1, estimated_usd=spec.estimatedUsd):
            controls.extend(control for control in evaluator.controls if control not in controls)
            break
        try:
            rows = adapter.fetch(query) if adapter else (_ for _ in ()).throw(ProviderError(ERROR_UNAVAILABLE, "adapter is unavailable"))
            for row in rows:
                normalized_row = dict(row)
                normalized_row.setdefault("sourceType", spec.role == "google-ai-overview" and "google-ai-overview" or getattr(adapter, "source_type", "web-search"))
                source = research.normalize_info_source(normalized_row, spec.name, query, run_id,
                    execution_order=order, fallback=fallback, model=spec.model or model or getattr(adapter, "model", None),
                    endpoint=spec.endpoint or getattr(adapter, "endpoint", None), clock=clock)
                sources.append(source)
            succeeded_roles.add(spec.role)
        except ProviderError as exc:
            controls.append(exc.code)
            sources.append(research.normalize_info_source({"status": "failed", "sourceType": "google-ai-overview" if spec.role == "google-ai-overview" else getattr(adapter, "source_type", "web-search"), "errorCode": exc.code,
                "errorMessage": str(exc), "retryable": exc.retryable}, spec.name, query, run_id,
                execution_order=order, fallback=fallback, model=spec.model, endpoint=spec.endpoint, clock=clock))
        except Exception:
            controls.append(ERROR_SCHEMA)
            sources.append(research.normalize_info_source({"status": "failed", "sourceType": "google-ai-overview" if spec.role == "google-ai-overview" else getattr(adapter, "source_type", "web-search"), "errorCode": ERROR_SCHEMA,
                "errorMessage": "provider response could not be normalized", "retryable": False}, spec.name, query, run_id,
                execution_order=order, fallback=fallback, model=spec.model, endpoint=spec.endpoint, clock=clock))
    if cache_put is not None and cache_key and sources:
        cache_put(cache_key, {"sources": sources, "providerPlan": plan.as_dict(), "model": model, "grounding": grounding})
    return sources, list(dict.fromkeys(controls))


# Explicit provider names are also exported as Provider aliases for callers
# that use the plan vocabulary rather than the adapter implementation suffix.
SerpApiProvider = SerpApiAdapter
BraveProvider = BraveAdapter
GeminiWebProvider = GeminiWebAdapter
GeminiAiOverviewProvider = GeminiAiOverviewAdapter

__all__ = ["ProviderError", "ProviderSpec", "ProviderPlan", "ProviderAdapter", "SerpApiAdapter", "BraveAdapter",
           "GeminiWebAdapter", "GeminiAiOverviewAdapter", "SerpApiProvider", "BraveProvider", "GeminiWebProvider",
           "GeminiAiOverviewProvider", "execute_provider_plan", "ERROR_UNAVAILABLE", "ERROR_EMPTY", "ERROR_AUTH",
           "ERROR_QUOTA", "ERROR_NETWORK", "ERROR_SCHEMA"]
