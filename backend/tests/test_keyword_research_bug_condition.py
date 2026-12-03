"""Exploration tests for Property 1 on the pre-fix research/admin code.

These tests intentionally pin the behavior observed before the feature fix.  A
passing test records either a reproduced defect or a behavior that was already
partially fixed, so the counterexamples remain reviewable without changing
production code.
"""
import importlib
import json

import pytest

import research


KEYWORD = "제주 여행 준비물"


@pytest.fixture
def h(s3_bucket, signing_secret):
    """Reload the Lambda boundary against the isolated moto-backed stores."""
    import access_controller
    import s3store

    importlib.reload(s3store)
    importlib.reload(access_controller)
    import handler

    importlib.reload(handler)
    access_controller._window = None
    return handler


def _event(action, token, **fields):
    return {
        "headers": {"X-Mablop-Token": token} if token else {},
        "body": json.dumps({"action": action, **fields}, ensure_ascii=False),
    }


def _body(response):
    return json.loads(response["body"])


def _member_token(create_user, make_session_token):
    user = create_user("keyword-bug-member")
    return make_session_token(user["userId"])


@pytest.mark.parametrize("fields", [{"links": []}, {}])
def test_keyword_only_request_is_classified_without_voc_validation(
    h, create_user, make_session_token, fields
):
    """Keyword-only requests carry an explicit non-VOC contract marker."""
    body = {"keyword": KEYWORD, **fields}
    observed = h._run_research(body)

    assert observed["contractType"] == "keyword-research"


def test_missing_source_id_crashes_material_summary_before_normalization():
    """Counterexample: raw provider records without sourceId are not normalized."""
    raw_provider_source = {
        "status": "succeeded",
        "sourceType": "web-search",
        "excerpt": "여행 준비 자료",
    }

    with pytest.raises(KeyError) as exc:
        research.summarize_sources(
            [raw_provider_source],
            lambda _prompt, _tokens: '{"facts": [{"text": "근거", "sourceIds": []}]}',
            keyword=KEYWORD,
        )

    assert exc.value.args == ("sourceId",)


def test_legacy_summary_schema_is_accepted_but_facts_are_lost_in_material_mode():
    """Counterexample: legacy ``facts`` JSON silently disappears in keyword mode."""
    source = {
        "sourceId": "src_legacy",
        "status": "succeeded",
        "sourceType": "web-search",
        "title": "자료",
        "normalizedUrl": "https://example.com/source",
        "excerpt": "여행 준비 자료",
    }
    legacy = '{"facts": [{"text": "중요한 사실", "sourceIds": ["src_legacy"]}]}'

    summary, info = research.summarize_sources(
        [source], lambda _prompt, _tokens: legacy, keyword=KEYWORD
    )

    assert info["called"] is True
    assert summary["facts"] == [{"text": "중요한 사실", "sourceIds": ["src_legacy"]}]
    assert summary["unverified"] == []
    assert summary["sourceIds"] == ["src_legacy"]


@pytest.mark.parametrize(
    "fetch_result, expected_control",
    [
        ((None, "serp_provider_unavailable"), "serp_provider_unavailable"),
        ((None, "ai_overview_unavailable"), "ai_overview_unavailable"),
    ],
)
def test_ai_overview_unavailable_has_control_but_no_provider_specific_source(
    h, monkeypatch, fetch_result, expected_control
):
    """Counterexample: unavailable overview is not persisted as a failed source."""
    import serp_ai_overview

    monkeypatch.setattr(serp_ai_overview, "fetch_ai_overview", lambda _keyword: fetch_result)
    source, controls = h._collect_ai_overview(KEYWORD)

    assert source is None
    assert controls == [expected_control]


def test_ai_overview_request_exception_has_no_partial_failure_source(h, monkeypatch):
    """Counterexample: request exceptions become a bare control only."""
    import serp_ai_overview

    def fail(_keyword):
        raise RuntimeError("upstream unavailable")

    monkeypatch.setattr(serp_ai_overview, "fetch_ai_overview", fail)
    source, controls = h._collect_ai_overview(KEYWORD)

    assert source is None
    assert controls == ["serp_request_failed"]


def test_brave_success_is_kept_but_overview_failure_is_not_a_source(h, monkeypatch):
    """Observed partial behavior: web sources survive, overview failure does not."""
    import bedrock
    import serp_ai_overview

    monkeypatch.setattr(
        h.research,
        "default_search_provider",
        lambda: lambda _query: {
            "results": [
                {
                    "title": "준비물 자료",
                    "url": "https://example.com/travel",
                    "description": "여행 준비 자료",
                }
            ]
        },
    )
    monkeypatch.setattr(h, "_research_fetch", lambda _url: "여행 준비 자료 본문")
    monkeypatch.setattr(
        serp_ai_overview,
        "fetch_ai_overview",
        lambda _keyword: (None, "ai_overview_unavailable"),
    )
    monkeypatch.setattr(
        bedrock,
        "text_generate",
        lambda *_args, **_kwargs: '{"overview":"요약","sections":[],"titleIdeas":[],"keywords":[]}',
    )

    result = h._run_research({"keyword": KEYWORD, "links": []})
    web_sources = [s for s in result["sources"] if s["sourceType"] == "web-search"]

    assert len(web_sources) == 1
    assert "ai_overview_unavailable" in result["controls"]
    assert any(
        s["sourceType"] == "google-ai-overview" and s["status"] in {"failed", "skipped"}
        for s in result["sources"]
    )


def test_member_spoofing_admin_body_gets_forbidden(
    h, create_user, make_session_token
):
    """Fixed: admin key/cost actions are server-gated; body role/userId never grant admin access."""
    token = _member_token(create_user, make_session_token)

    for action in ("admin-cost-summary", "admin-gemini-key-status"):
        response = h.handler(
            _event(
                action,
                token,
                role="admin",
                userId="u_other_user_0000000",
            )
        )
        body = _body(response)
        assert response["statusCode"] == 403
        assert body["error"]["code"] == "forbidden"

