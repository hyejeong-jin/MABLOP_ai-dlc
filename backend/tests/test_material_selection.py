"""Task 2.1: run-id normalization and ownership-checked material resolution."""
import pytest
from hypothesis import given, settings, strategies as st

import drafting_engine as de
import research_store
import user_scope
from errors import MablopError


def _src(sid, run_id, **kw):
    value = {
        "sourceId": sid, "runId": run_id, "sourceType": "primary-link", "title": "자료",
        "domain": "example.com", "url": "https://example.com/" + sid,
        "normalizedUrl": "https://example.com/" + sid, "collectedAt": "2025-01-01T00:00:00.000Z",
        "status": "succeeded", "errorCode": None, "errorMessage": None,
        "excerpt": "발췌-" + sid, "sourceLabel": "fact",
    }
    value.update(kw)
    return value


def _save(run_id, sources, status="completed", with_summary=True):
    summary_id = "summary_" + run_id[4:]
    research_store.save_research_bundle(
        sources,
        {"summaryId": summary_id, "runId": run_id, "facts": [], "sourceIds": []},
        {"runId": run_id, "status": status, "summaryId": summary_id if with_summary else None,
         "requestedAt": "2025-01-01T00:00:00.000Z", "completedAt": None},
    )


RUN_A, RUN_B, RUN_C = "run_" + "a" * 32, "run_" + "b" * 32, "run_" + "c" * 32
S1, S2, S3 = "src_" + "1" * 32, "src_" + "2" * 32, "src_" + "3" * 32


def test_normalize_keeps_first_occurrence_order_and_dedupes():
    assert de.normalize_research_run_ids(["b", "a", "b", "c", "a"]) == ["b", "a", "c"]
    assert de.normalize_research_run_ids(None) == []


@pytest.mark.parametrize("bad", ["run", {"a": 1}, [1], [None], [""], ["a", ["b"]], [str(i) for i in range(21)]])
def test_normalize_rejects_invalid_input(bad):
    with pytest.raises(MablopError) as err:
        de.normalize_research_run_ids(bad)
    assert err.value.code == "bad_request"


def test_normalize_allows_exactly_twenty_ids():
    ids = [f"r{i}" for i in range(20)]
    assert de.normalize_research_run_ids(ids) == ids


@settings(max_examples=100)
@given(st.lists(st.text(min_size=1, max_size=4).filter(lambda s: s.strip()), max_size=20))
def test_normalize_property_order_unique(ids):
    out = de.normalize_research_run_ids(ids)
    assert out == list(dict.fromkeys(ids))


def test_resolve_includes_only_succeeded_sources_and_dedupes_shared_source(s3_bucket, acting_user_id):
    _save(RUN_A, [_src(S1, RUN_A), _src(S2, RUN_A, status="failed", title=None, excerpt="", errorCode="timeout"),
                  _src(S3, RUN_A, status="skipped", title=None, excerpt="", errorCode="skipped")], status="partial")

    out = de.resolve_materials([RUN_A, RUN_A], acting_user_id)

    assert [r["runId"] for r in out["runs"]] == [RUN_A]
    assert [s["sourceId"] for s in out["sources"]] == [S1]
    assert len(out["summary"]["summaries"]) == 1
    assert out["excludedResearchRuns"] == []


def test_resolve_first_run_wins_when_runs_share_a_source_id(s3_bucket, acting_user_id, monkeypatch):
    def fake_read(run_id):
        return {"run": {"runId": run_id, "status": "completed"}, "summary": None,
                "sources": [_src(S1, run_id, excerpt=f"from-{run_id}")]}

    monkeypatch.setattr(research_store, "read_run_material", fake_read)
    out = de.resolve_materials([RUN_B, RUN_A], acting_user_id)
    assert [s["sourceId"] for s in out["sources"]] == [S1]
    assert out["sources"][0]["runId"] == RUN_B
    assert [r["runId"] for r in out["runs"]] == [RUN_B, RUN_A]


def test_resolve_records_missing_and_foreign_runs_without_failing(s3_bucket, acting_user_id, other_user_id):
    with user_scope.bind(other_user_id):
        _save(RUN_C, [_src(S3, RUN_C)])
    _save(RUN_A, [_src(S1, RUN_A)])

    out = de.resolve_materials([RUN_C, "run_" + "9" * 32, RUN_A], acting_user_id)

    assert [s["sourceId"] for s in out["sources"]] == [S1]
    assert out["excludedResearchRuns"] == [
        {"runId": RUN_C, "reason": "not_found", "retryable": False},
        {"runId": "run_" + "9" * 32, "reason": "not_found", "retryable": False},
    ]


def test_resolve_excludes_failed_run_as_retryable(s3_bucket, acting_user_id):
    _save(RUN_A, [_src(S1, RUN_A, status="failed", title=None, excerpt="", errorCode="timeout")], status="failed")
    out = de.resolve_materials([RUN_A], acting_user_id)
    assert out["runs"] == [] and out["sources"] == []
    assert out["excludedResearchRuns"] == [{"runId": RUN_A, "reason": "failed", "retryable": True}]


def test_resolve_unreadable_id_is_excluded_not_raised(s3_bucket, acting_user_id):
    out = de.resolve_materials(["../escape"], acting_user_id)
    assert out["excludedResearchRuns"][0]["runId"] == "../escape"
    assert out["sources"] == []


def test_resolve_with_no_selection_is_empty(s3_bucket, acting_user_id):
    out = de.resolve_materials([], acting_user_id)
    assert out == {"runs": [], "sources": [], "excludedResearchRuns": [], "summary": {"summaries": []}}
