"""Task 2.2: property tests for research-run selection, ownership and prompt/provenance linkage."""
from unittest import mock

import pytest
from hypothesis import given, settings, strategies as st

import drafting_engine as de
import prompt_builder
import research_store
import user_scope
from errors import MablopError

OWNER, OTHER = "u_" + "a" * 16, "u_" + "b" * 16
POOL = [f"run_{i:02d}" for i in range(12)]


def _material(run_id):
    sid = "src_" + run_id
    return {
        "run": {"runId": run_id, "status": "completed"},
        "summary": None,
        "sources": [{
            "sourceId": sid, "runId": run_id, "title": "t-" + run_id, "domain": "example.com",
            "url": "https://example.com/" + sid, "status": "succeeded",
            "excerpt": "EXCERPT<" + run_id + ">", "sourceLabel": "fact",
        }],
    }


def _fake_store(owned_by_owner, owned_by_other):
    """read_run_material that only sees runs under the currently bound user's prefix."""
    data = {OWNER: set(owned_by_owner), OTHER: set(owned_by_other)}

    def fake_read(run_id):
        if run_id not in data.get(user_scope.current_user_id(), set()):
            raise MablopError("not_found", "run not found")
        return _material(run_id)

    return fake_read


run_subset = st.sets(st.sampled_from(POOL))
selection = st.lists(st.sampled_from(POOL + ["run_unknown"]), max_size=20)


# Feature: ai-draft-development-chatbot, Property 2: researchRunIds selection preserves order and ownership, dedupes (max 20, first-occurrence, only verified owner)
# **Validates: Requirements 2.1, 2.2**
@settings(max_examples=100, deadline=None)
@given(sel=selection, mine=run_subset, theirs=run_subset)
def test_property_2_selection_preserves_order_and_ownership(sel, mine, theirs):
    expected_ids = list(dict.fromkeys(sel))
    assert de.normalize_research_run_ids(sel) == expected_ids

    with mock.patch.object(research_store, "read_run_material", _fake_store(mine, theirs)):
        out = de.resolve_materials(sel, OWNER)

    resolved = [r["runId"] for r in out["runs"]]
    excluded = [e["runId"] for e in out["excludedResearchRuns"]]
    # Only verified-owner runs are used, in first-occurrence selection order.
    assert resolved == [r for r in expected_ids if r in mine]
    # Everything else (foreign, unknown) is excluded, never silently included.
    assert excluded == [r for r in expected_ids if r not in mine]
    assert all(e["reason"] == "not_found" for e in out["excludedResearchRuns"])
    # Sources never come from a run the owner doesn't hold, and appear once.
    assert [s["runId"] for s in out["sources"]] == resolved
    assert len({s["sourceId"] for s in out["sources"]}) == len(out["sources"])


# Feature: ai-draft-development-chatbot, Property 2: researchRunIds selection preserves order and ownership, dedupes (max 20, first-occurrence, only verified owner)
# **Validates: Requirements 2.1, 2.2**
@settings(max_examples=100, deadline=None)
@given(extra=st.integers(min_value=1, max_value=10))
def test_property_2_more_than_twenty_ids_rejected(extra):
    with pytest.raises(MablopError) as err:
        de.normalize_research_run_ids([f"r{i}" for i in range(20 + extra)])
    assert err.value.code == "bad_request"


# Feature: ai-draft-development-chatbot, Property 3: prompt and provenance point to the same actual material set (unselected runs/sources never in prompt nor provenance)
# **Validates: Requirements 2.3, 2.4**
@settings(max_examples=100, deadline=None)
@given(sel=selection, mine=run_subset)
def test_property_3_prompt_and_provenance_share_material_set(sel, mine):
    with mock.patch.object(research_store, "read_run_material", _fake_store(mine, set(POOL))):
        out = de.resolve_materials(sel, OWNER)

    context = {"summary": None, "sources": out["sources"], "voc": [], "runId": None, "runStatus": None}
    prompt = prompt_builder.build_prompt(
        {}, [], "title", "outline", "notes", {}, token_cap=1_000_000, research_context=context)
    provenance = de.build_provenance("draft1", "body", context, False)

    used = {r for r in dict.fromkeys(sel) if r in mine}
    prov_ids = {s["sourceId"] for s in provenance["sources"]}
    assert prov_ids == {"src_" + r for r in used}

    for run_id in POOL + ["run_unknown"]:
        in_prompt = ("EXCERPT<" + run_id + ">") in prompt and ("src_" + run_id) in prompt
        in_prov = ("src_" + run_id) in prov_ids
        assert in_prompt == in_prov == (run_id in used)
        if run_id not in used:  # unselected / unowned never leaks in either place
            assert ("EXCERPT<" + run_id + ">") not in prompt
            assert ("src_" + run_id) not in prompt

