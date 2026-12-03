import pytest

import contracts
from errors import MablopError


class Context:
    def __init__(self, user_id):
        self.user_id = user_id


def test_feature_action_contract_contains_user_owned_actions():
    assert contracts.NEW_ACTIONS == (
        contracts.VOC_ACTIONS
        | contracts.RESEARCH_ACTIONS
        | contracts.ACTIVITY_ACTIONS
        | contracts.GEMINI_KEY_ACTIONS
        | contracts.ADMIN_USAGE_ACTIONS
    )
    assert "create-voc" in contracts.NEW_ACTIONS
    assert "run-research" in contracts.NEW_ACTIONS
    assert "get-activity" in contracts.NEW_ACTIONS


def test_acting_user_uses_verified_context_not_request_identity():
    acting = contracts.acting_user(Context("u_0123456789abcdef"))
    assert acting.user_id == "u_0123456789abcdef"
    assert "userId" in contracts.IGNORED_IDENTITY_FIELDS
    assert "loginId" in contracts.IGNORED_IDENTITY_FIELDS


@pytest.mark.parametrize("ctx", [Context(None), Context(""), object()])
def test_acting_user_fails_closed_without_verified_user(ctx):
    with pytest.raises(MablopError) as exc:
        contracts.acting_user(ctx)
    assert exc.value.code == "unauthorized"


def test_common_identifier_and_timestamp_contracts_are_canonical():
    record_id = contracts.new_id("voc")
    assert contracts.validate_id(record_id, "voc") == record_id
    timestamp = contracts.iso_ms()
    assert timestamp.endswith("Z") and len(timestamp) == 24
    assert contracts.parse_iso_ms(timestamp).tzinfo is not None


def test_pagination_and_enum_validation_contract():
    assert contracts.pagination({"limit": 2, "cursor": "next"}) == {
        "limit": 2,
        "cursor": "next",
    }
    assert contracts.enum_value("confirmed", frozenset(contracts.VOC_STATUSES), "status") == "confirmed"
    with pytest.raises(MablopError) as exc:
        contracts.pagination({"limit": 0})
    assert exc.value.code == "validation_error"


def test_user_owned_key_contract_remains_relative_only():
    assert contracts.USER_DATA_RELATIVE_PREFIXES
    assert all(not prefix.startswith("users/") for prefix in contracts.USER_DATA_RELATIVE_PREFIXES)


def test_research_request_contracts_are_separate_from_persisted_source_types():
    from contracts import research as research_contracts

    keyword = research_contracts.classify_research_request({"keyword": "여행 준비물"})
    assert keyword == {
        "contractType": "keyword-research",
        "keyword": "여행 준비물",
        "links": [],
    }
    assert research_contracts.classify_research_request(
        {"keyword": "여행 준비물", "links": []}
    )["contractType"] == "keyword-research"
    assert research_contracts.classify_research_request(
        {"keyword": "여행 준비물", "links": ["https://example.com"]}
    )["contractType"] == "link-research"
    assert "keyword-research" not in research_contracts.SOURCE_TYPES
    assert "gemini-web" in research_contracts.SOURCE_TYPES


def test_provider_info_source_requires_modern_fields_and_provenance():
    from contracts import research as research_contracts

    valid = {
        "sourceId": "src_provider",
        "sourceType": "gemini-web",
        "provider": "gemini-web",
        "title": "자료",
        "providerReference": "ref-123",
        "query": "여행",
        "collectedAt": "2025-01-01T00:00:00Z",
        "status": "succeeded",
        "sourceLabel": "fact",
        "provenance": {
            "provider": "gemini-web", "query": "여행", "executionOrder": 0,
            "fallback": False, "cacheHit": False,
        },
    }
    assert research_contracts.validate_info_source(valid) == valid
    for field in ("query", "sourceLabel", "provenance"):
        invalid = {key: value for key, value in valid.items() if key != field}
        with pytest.raises(MablopError):
            research_contracts.validate_info_source(invalid)


def test_failed_provider_source_requires_retryability_and_error_details():
    from contracts import research as research_contracts

    source = {
        "sourceId": "src_failed", "sourceType": "google-ai-overview",
        "provider": "serpapi", "query": "여행",
        "collectedAt": "2025-01-01T00:00:00Z", "status": "failed",
        "sourceLabel": "unavailable", "errorCode": "timeout",
        "errorMessage": "timed out", "retryable": True,
        "provenance": {"provider": "serpapi", "query": "여행", "executionOrder": 1,
                        "fallback": True, "cacheHit": False},
    }
    assert research_contracts.validate_info_source(source)["retryable"] is True
