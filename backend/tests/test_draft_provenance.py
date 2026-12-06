"""Task 2.3: source-id dedupe and provenance for multi-run drafts (Req 3.4-3.8, 5.1-5.6, 11.5-11.7)."""
import importlib

import pytest

import research_store
import s3store

RUN_A, RUN_B = "run_" + "a" * 32, "run_" + "b" * 32
S1, S2, S3 = "src_" + "1" * 32, "src_" + "2" * 32, "src_" + "3" * 32


@pytest.fixture
def de(monkeypatch, s3_bucket, signing_secret):
    monkeypatch.setenv("MABLOP_TEXT_MODEL", "test-model")
    import drafting_engine

    importlib.reload(drafting_engine)
    captured = {"prompts": []}
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda q: ["STYLE"])
    monkeypatch.setattr(drafting_engine, "_load_profile", lambda: {"tone": "t"})

    def fake_generate(prompt, model):
        captured["prompts"].append(prompt)
        return "# t\n\nbody"

    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", fake_generate)
    drafting_engine.captured = captured
    return drafting_engine


def _src(sid, run_id, **kw):
    value = {
        "sourceId": sid, "runId": run_id, "sourceType": "primary-link", "title": "T-" + sid[-4:],
        "domain": "example.com", "url": "https://example.com/" + sid[-4:],
        "normalizedUrl": "https://example.com/" + sid[-4:], "collectedAt": "2025-01-01T00:00:00.000Z",
        "status": "succeeded", "errorCode": None, "errorMessage": None,
        "excerpt": "EXCERPT-" + run_id[4:8] + "-" + sid[-4:], "sourceLabel": "fact",
    }
    value.update(kw)
    return value


def _save(run_id, sources, facts=None):
    summary_id = "summary_" + run_id[4:]
    research_store.save_research_bundle(
        sources,
        {"summaryId": summary_id, "runId": run_id, "facts": facts or [],
         "sourceIds": [s["sourceId"] for s in sources]},
        {"runId": run_id, "status": "completed", "summaryId": summary_id,
         "requestedAt": "2025-01-01T00:00:00.000Z", "completedAt": None},
    )


def test_shared_source_id_appears_once_with_first_run_in_prompt_and_provenance(de, monkeypatch):
    by_run = {RUN_A: [_src(S1, RUN_A), _src(S2, RUN_A)], RUN_B: [_src(S1, RUN_B), _src(S3, RUN_B)]}
    monkeypatch.setattr(research_store, "read_run_material", lambda run_id: {
        "run": {"runId": run_id, "status": "completed"}, "summary": None, "sources": by_run[run_id]})

    result = de.generate_draft({"title": "t", "researchRunIds": [RUN_A, RUN_B]})

    ids = [s["sourceId"] for s in result["provenance"]["sources"]]
    assert ids == [S1, S2, S3]
    prompt = de.captured["prompts"][-1]
    assert prompt.count("source " + S1) == 1
    assert "EXCERPT-" + "aaaa-" + S1[-4:] in prompt
    assert "EXCERPT-bbbb-" + S1[-4:] not in prompt  # second run's copy never reaches the prompt
    assert result["researchSourceIds"] == ids
    assert result["provenance"]["researchRunIds"] == [RUN_A, RUN_B]


def test_provenance_keeps_title_domain_safe_url_and_fact_segment_links(de):
    _save(RUN_A, [_src(S1, RUN_A), _src(S2, RUN_A, url="javascript:alert(1)")],
          facts=[{"text": "사실", "sourceIds": [S1, "src_" + "9" * 32]},
                 {"text": "근거 없음", "sourceIds": ["src_" + "9" * 32]}])

    prov = de.generate_draft({"title": "t", "researchRunIds": [RUN_A]})["provenance"]

    first, second = prov["sources"]
    assert (first["title"], first["domain"], first["url"]) == ("T-" + S1[-4:], "example.com", "https://example.com/" + S1[-4:])
    assert second["url"] is None  # unsafe scheme never becomes a link
    facts = [s for s in prov["segments"] if s["text"] == "사실"][0]
    assert facts["label"] == "fact" and facts["sourceIds"] == [S1]
    orphan = [s for s in prov["segments"] if s["text"] == "근거 없음"][0]
    assert orphan["label"] == "unverified" and orphan["sourceIds"] == []


def test_non_fact_labels_are_never_listed_as_sources(de):
    _save(RUN_A, [_src(S1, RUN_A), _src(S2, RUN_A, sourceLabel="generated"),
                  _src(S3, RUN_A, sourceLabel="user-input")])

    result = de.generate_draft({"title": "t", "researchRunIds": [RUN_A]})

    assert [s["sourceId"] for s in result["provenance"]["sources"]] == [S1]
    assert "source " + S2 not in de.captured["prompts"][-1]


def test_no_materials_writes_no_sidecar_and_no_source_count(de):
    result = de.generate_draft({"title": "t"})

    assert "provenance" not in result and "researchSourceIds" not in result
    assert not s3store.key_exists(de._provenance_key(result["draftId"]))
    assert "provenance" not in de.get_result({"id": result["draftId"]})


def test_only_unusable_runs_give_no_sidecar_but_report_exclusions(de, other_user_id):
    result = de.generate_draft({"title": "t", "researchRunIds": ["run_" + "9" * 32]})

    assert "provenance" not in result and "researchSourceIds" not in result
    assert not s3store.key_exists(de._provenance_key(result["draftId"]))
    assert result["excludedResearchRuns"] == [
        {"runId": "run_" + "9" * 32, "reason": "not_found", "retryable": False}]


def test_stored_sidecar_matches_response_and_is_read_back(de):
    _save(RUN_A, [_src(S1, RUN_A)])

    result = de.generate_draft({"title": "t", "researchRunIds": [RUN_A]})

    assert de.get_result({"id": result["draftId"]})["provenance"] == result["provenance"]


def test_build_provenance_dedupes_direct_duplicates_first_wins(de):
    ctx = {"summary": {}, "voc": [], "sources": [
        {"sourceId": S1, "title": "first", "url": "https://a.example/x", "sourceLabel": "fact"},
        {"sourceId": S1, "title": "second", "url": "https://b.example/x", "sourceLabel": "fact"}]}
    prov = de.build_provenance("d", "md", ctx, False)
    assert [(s["sourceId"], s["title"]) for s in prov["sources"]] == [(S1, "first")]
