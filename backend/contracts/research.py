"""Contracts for user-scoped content research storage."""
from __future__ import annotations

from typing import Any

from errors import MablopError
from research import normalize_url, URLValidationError

# Request contracts and persisted source types are deliberately separate.  A
# keyword request is an input mode, never a source record type.
VOC_SOURCE_TYPES = frozenset({"voc"})
SOURCE_TYPES = frozenset({
    "primary-link",
    "web-search",
    "google-ai-overview",
    "gemini-web",
    "gemini-ai-overview",
    "voc",
})
REQUEST_CONTRACTS = frozenset({"keyword-research", "link-research"})
SOURCE_STATUSES = frozenset({"succeeded", "failed", "skipped"})
RUN_STATUSES = frozenset({"completed", "partial", "failed", "budget-exhausted"})


def _invalid(message: str) -> MablopError:
    return MablopError("validation_error", message)


def validate_voc_source_type(value: Any) -> str:
    """Validate the source type accepted by the VOC boundary only."""
    if value not in VOC_SOURCE_TYPES:
        raise _invalid("sourceType is invalid")
    return value


def validate_keyword_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a keyword-only research request without applying VOC rules."""
    if not isinstance(payload, dict):
        raise _invalid("research request must be an object")
    keyword = payload.get("keyword")
    if not isinstance(keyword, str):
        raise _invalid("keyword must be a string of 1 to 80 characters")
    keyword = keyword.strip()
    if not 1 <= len(keyword) <= 80:
        raise _invalid("keyword must be a string of 1 to 80 characters")
    links = payload.get("links", [])
    if links is None:
        links = []
    if links != []:
        raise _invalid("keyword research does not accept primary links")
    return {"contractType": "keyword-research", "keyword": keyword, "links": []}


def validate_link_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate the link-research mode while preserving the 0-5 helper range."""
    if not isinstance(payload, dict):
        raise _invalid("research request must be an object")
    links = payload.get("links", [])
    if links is None:
        links = []
    if not isinstance(links, list):
        raise _invalid("links must be an array")
    return {"contractType": "link-research", "links": links}


def classify_research_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Classify research input before any VOC/source validation is attempted.

    Empty or omitted links select keyword research.  Non-empty links retain the
    existing primary-link contract and its URL/cardinality validator.
    """
    if not isinstance(payload, dict):
        raise _invalid("research request must be an object")
    links = payload.get("links", [])
    if links is None:
        links = []
    if links == []:
        return validate_keyword_request(payload)
    result = validate_link_request(payload)
    keyword = payload.get("keyword")
    if isinstance(keyword, str):
        result["keyword"] = keyword.strip()
    return result
def source_url(value: Any) -> str:
    """Return the canonical URL used by source records and cache keys."""
    if not isinstance(value, str):
        raise _invalid("url must be a string")
    try:
        return normalize_url(value)
    except URLValidationError as exc:
        raise _invalid(str(exc)) from exc


def validate_info_source(source: dict[str, Any]) -> dict[str, Any]:
    """Validate an Info_Source while retaining the legacy source shape.

    Older link records predate provider provenance and remain valid through
    ``validate_source``.  Provider records are identified by ``provider`` or
    ``provenance`` and must carry the complete modern contract.
    """
    record = validate_source(source)
    modern = "provider" in record or "provenance" in record or "providerReference" in record
    if not modern:
        return record

    for field in ("query", "collectedAt", "sourceLabel"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise _invalid(f"{field} is required for provider source")
    provider = record.get("provider")
    if not isinstance(provider, str) or not provider.strip():
        raise _invalid("provider is required for provider source")

    status = record["status"]
    if status == "succeeded":
        if not isinstance(record.get("title"), str) or not record["title"].strip():
            raise _invalid("title is required for successful source")
        if not _has_source_reference(record):
            raise _invalid("successful source requires a URL or provider reference")
    else:
        if not isinstance(record.get("errorCode"), str) or not record["errorCode"].strip():
            raise _invalid("non-success source must include errorCode")
        if not isinstance(record.get("errorMessage"), str) or not record["errorMessage"].strip():
            raise _invalid("non-success source must include errorMessage")
        if not isinstance(record.get("retryable"), bool):
            raise _invalid("non-success source must include retryable")

    provenance = record.get("provenance")
    if not isinstance(provenance, dict):
        raise _invalid("provenance is required for provider source")
    for field in ("provider", "query", "executionOrder", "fallback", "cacheHit"):
        if field not in provenance:
            raise _invalid(f"provenance.{field} is required")
    if not isinstance(provenance["provider"], str) or not provenance["provider"].strip():
        raise _invalid("provenance.provider is invalid")
    if not isinstance(provenance["query"], str) or not provenance["query"].strip():
        raise _invalid("provenance.query is invalid")
    if isinstance(provenance["executionOrder"], bool) or not isinstance(provenance["executionOrder"], int) or provenance["executionOrder"] < 0:
        raise _invalid("provenance.executionOrder is invalid")
    if not isinstance(provenance["fallback"], bool) or not isinstance(provenance["cacheHit"], bool):
        raise _invalid("provenance fallback and cacheHit must be boolean")
    return record


def _has_source_reference(source: dict[str, Any]) -> bool:
    """Return whether a source has a safe URL or non-empty provider reference."""
    for field in ("normalizedUrl", "url"):
        if isinstance(source.get(field), str) and source[field].strip():
            return True
    for field in ("providerReference", "providerRef", "reference"):
        if isinstance(source.get(field), str) and source[field].strip():
            return True
    return False


def validate_source(source: dict[str, Any]) -> dict[str, Any]:
    """Validate the stable fields of an Info_Source without dropping failures.

    This is intentionally backward compatible with pre-provenance link records;
    callers needing the modern provider contract should use
    :func:`validate_info_source`.
    """
    if not isinstance(source, dict):
        raise _invalid("source must be an object")
    if not isinstance(source.get("sourceId"), str) or not source["sourceId"].startswith("src_"):
        raise _invalid("sourceId is invalid")
    if source.get("sourceType") not in SOURCE_TYPES:
        raise _invalid("sourceType is invalid")
    if source.get("status") not in SOURCE_STATUSES:
        raise _invalid("source status is invalid")
    if source.get("normalizedUrl") is not None:
        source["normalizedUrl"] = source_url(source["normalizedUrl"])
    if source.get("status") == "failed" and not source.get("errorMessage") and not source.get("errorCode"):
        raise _invalid("failed source must include an error")
    return source


def validate_run(run: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(run, dict) or not isinstance(run.get("runId"), str) or not run["runId"].startswith("run_"):
        raise _invalid("runId is invalid")
    if run.get("status") not in RUN_STATUSES:
        raise _invalid("run status is invalid")
    return run


def validate_summary(summary: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(summary, dict) or not isinstance(summary.get("summaryId"), str) or not summary["summaryId"].startswith("summary_"):
        raise _invalid("summaryId is invalid")
    return summary
