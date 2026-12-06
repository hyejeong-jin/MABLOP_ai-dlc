"""Task 2.4: generate-draft accepts researchRunIds only (Req 3.3-3.7, 5.1-5.4, 12.1-12.3).

materialText, the single researchRunId and pasted material are rejected with bad_request before
any model call. Normalized materials and excludedResearchRuns reach the prompt, the stored
provenance sidecar and the response. moto S3 backs storage; Bedrock is an in-process fake.
"""
import importlib

import pytest

import research_store
import s3store
import user_scope
from errors import MablopError

RUN_A, RUN_B = "run_" + "a" * 32, "run_" + "b" * 32
S1, S2 = "src_" + "1" * 32, "src_" + "2" * 32


@pytest.fixture
def de(monkeypatch, s3_bucket, signing_secret):
    monkeypatch.setenv("MABLOP_TEXT_MODEL", "test-model")
    import drafting_engine

    importlib.reload(drafting_engine)
    prompts = []
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda q: ["STYLE"])
    monkeypatch.setattr(drafting_engine, "_load_profile", lambda: {"tone": "t"})

    def fake_generate(prompt, model):
        prompts.append(prompt)
        return "# t\n\nbody"

    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", fake_generate)
    drafting_engine.prompts = prompts
    return drafting_engine


def _save(run_id, sid, excerpt):
    summary_id = "summary_" + run_id[4:]
    research_store.save_research_bundle(
        [{
            "sourceId": sid, "runId": run_id, "sourceType": "primary-link", "title": "T", "domain": "example.com",
            "url": "https://example.com/" + sid[-4:], "normalizedUrl": "https://example.com/" + sid[-4:],
            "collectedAt": "2025-01-01T00:00:00.000Z", "status": "succeeded", "errorCode": None,
            "errorMessage": None, "excerpt": excerpt, "sourceLabel": "fact",
        }],
        {"summaryId": summary_id, "runId": run_id, "facts": [{"text": "F", "sourceIds": [sid]}], "sourceIds": [sid]},
        {"runId": run_id, "status": "completed", "summaryId": summary_id,
         "requestedAt": "2025-01-01T00:00:00.000Z", "completedAt": None},
    )


@pytest.mark.parametrize("payload", [
    {"materialText": "붙여넣은 재료"},
    {"materialText": ""},
    {"materialText": None},
    {"researchRunId": RUN_A},
    {"researchRunId": RUN_A, "researchRunIds": [RUN_A]},
    {"materialText": "x", "researchRunIds": [RUN_A]},
])
def test_deprecated_material_fields_are_rejected_before_any_call(de, payload):
    _save(RUN_A, S1, "EXCERPT-A")
    with pytest.raises(MablopError) as info:
        de.generate_draft({"title": "t", **payload})
    assert info.value.code == "bad_request"
    assert "no longer supported" in info.value.message
    assert de.prompts == []


def test_run_ids_reach_prompt_provenance_sidecar_and_response(de):
    _save(RUN_A, S1, "EXCERPT-A")
    result = de.generate_draft({"title": "t", "researchRunIds": [RUN_A, "run_" + "f" * 32, RUN_A]})

    assert "EXCERPT-A" in de.prompts[-1]
    assert result["researchRunIds"] == [RUN_A]
    assert result["excludedResearchRuns"] == [{"runId": "run_" + "f" * 32, "reason": "not_found", "retryable": False}]
    provenance = result["provenance"]
    assert [s["sourceId"] for s in provenance["sources"]] == [S1]
    assert provenance["researchRunIds"] == [RUN_A]
    assert provenance["excludedResearchRuns"] == result["excludedResearchRuns"]
    assert not any(seg["label"] == "user-input" for seg in provenance["segments"])
    stored = s3store.read_json_optional(s3store.user_key(f"generated-posts/{result['draftId']}.provenance.json"))
    assert stored is not None and stored[0]["excludedResearchRuns"] == result["excludedResearchRuns"]


def test_only_unusable_runs_give_no_provenance_but_report_exclusions(de, other_user_id):
    with user_scope.bind(other_user_id):
        _save(RUN_B, S2, "FOREIGN")
    result = de.generate_draft({"title": "t", "researchRunIds": [RUN_B]})

    assert "provenance" not in result and "researchSourceIds" not in result
    assert result["researchRunIds"] == []
    assert result["excludedResearchRuns"] == [{"runId": RUN_B, "reason": "not_found", "retryable": False}]
    assert "FOREIGN" not in de.prompts[-1] and "RESEARCH_CONTEXT" not in de.prompts[-1]


def test_no_selection_keeps_the_legacy_response_shape(de):
    result = de.generate_draft({"title": "t"})
    assert not {"provenance", "researchRunIds", "excludedResearchRuns", "researchSourceIds"} & set(result)


def test_handler_maps_deprecated_field_to_400(s3_bucket, signing_secret, monkeypatch):
    import handler

    importlib.reload(handler)
    with pytest.raises(MablopError) as info:
        handler._generate_draft({"action": "generate-draft", "title": "t", "materialText": "x"},
                                type("Ctx", (), {"role": "member", "tier": "quality"})())
    assert info.value.code == "bad_request"
