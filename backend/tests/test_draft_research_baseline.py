"""Task 1.1 baseline: research stages/terminal states, source counts, usage, materialText.

Pins CURRENT behavior before the ai-draft-development-chatbot changes (Req 1.1-1.6, 3.6-3.7,
5.1-5.6, 12.1, 12.3). Nothing here calls a real provider or AWS: storage is moto S3, the
collector, search provider and Bedrock are in-process fakes that record every call.

Where a test is named ``current_*`` it asserts a behavior the spec wants to change; the later
tasks (2.x, 8.x) must update those assertions deliberately.
"""
import importlib
import json
import re
from pathlib import Path

import pytest

import prompt_builder
import research_store
from errors import MablopError

REPO = Path(__file__).resolve().parents[2]
KEYWORD = "제주 웨딩 스냅"
LINKS = [{"url": f"https://site{i}.example/p"} for i in (1, 2, 3)]
TERMINAL_STATUSES = {"completed", "partial", "failed", "budget-exhausted"}
PASTED = "PASTED-MATERIAL-UNIQUE"
STAGE_KEYS = {"progress", "stage", "stages", "events", "requestId"}


# --- fakes -------------------------------------------------------------------------------


class FakeProviders:
    """Records collector / search / model calls in the order they happen."""

    def __init__(self):
        self.order = []
        self.fail_urls = set()
        self.search_results = 3
        self.prompts = []

    def fetch(self, url):
        self.order.append(("fetch", url))
        if url in self.fail_urls:
            raise RuntimeError("blocked")
        return f"본문 {url} " * 5

    def search(self, query):
        self.order.append(("search", query))
        return [
            {"url": f"https://found{i}.example/r", "title": f"결과 {i}", "description": f"설명 {i}"}
            for i in range(1, self.search_results + 1)
        ]

    def generate(self, prompt, model, max_tokens=0, **_kw):
        self.order.append(("model", None))
        self.prompts.append(prompt)
        ids = re.findall(r"source (src_[0-9a-f]+)", prompt)
        cited = ids[0] if ids else "src_none"
        if "RESEARCH_CONTEXT" in prompt or "DATA:" not in prompt:
            return "# 제목\n\n본문"
        return json.dumps({
            "overview": "요약",
            "sections": [{"heading": "자료", "points": [{"text": "사실", "sourceIds": [cited]}]}],
            "titleIdeas": [], "keywords": [],
        }, ensure_ascii=False)

    def kinds(self):
        return [kind for kind, _ in self.order]


@pytest.fixture
def fake():
    return FakeProviders()


@pytest.fixture
def h(s3_bucket, signing_secret, fake, monkeypatch):
    import bedrock
    import s3store

    importlib.reload(s3store)
    import handler

    importlib.reload(handler)
    monkeypatch.setattr(handler, "_research_fetch", fake.fetch)
    monkeypatch.setattr(handler.research, "default_search_provider", lambda: fake.search)
    monkeypatch.setattr(handler, "_collect_ai_overview", lambda keyword: (None, []))
    monkeypatch.setattr(bedrock, "text_generate", fake.generate)
    return handler


@pytest.fixture
def de(monkeypatch, s3_bucket, signing_secret, fake, h):
    monkeypatch.setenv("MABLOP_TEXT_MODEL", "test-model")
    monkeypatch.setenv("MABLOP_EMBED_MODEL", "test-embed")
    import drafting_engine

    importlib.reload(drafting_engine)
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda q: ["STYLE"])
    monkeypatch.setattr(drafting_engine, "_load_profile", lambda: {"tone": "t"})

    def draft_generate(prompt, model, *a, **kw):
        fake.prompts.append(prompt)
        return "# 제목\n\n본문"

    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", draft_generate)
    return drafting_engine


def _run(h, **fields):
    fields.setdefault("links", LINKS)
    fields.setdefault("keyword", KEYWORD)
    return h._run_research(fields)


# --- research stages and terminal states (Req 1.1-1.6, 12.1) ----------------------------


def test_current_run_returns_only_a_terminal_result_without_progress_stages(h, fake):
    result = _run(h)

    assert result["status"] in TERMINAL_STATUSES
    assert result["status"] == "completed"
    # Task 3.1 adds only the additive stage/terminalStatus/progressVersion fields.
    assert not ({"progress", "stages", "events", "requestId"} & set(result))
    assert result["stage"] == "saving" and result["terminalStatus"] == "completed"


def test_run_executes_collect_then_search_then_summary_in_order(h, fake):
    _run(h)

    kinds = fake.kinds()
    assert kinds.index("search") > max(i for i, k in enumerate(kinds) if k == "fetch" and i < kinds.index("search"))
    assert kinds[-1] == "model"  # one summary call is the last stage
    assert kinds.count("model") == 1


def test_partial_run_keeps_successful_sources_and_reports_partial(h, fake):
    fake.fail_urls = {"https://site2.example/p"}

    result = _run(h)

    assert result["status"] == "partial"
    statuses = [s["status"] for s in result["sources"]]
    assert "failed" in statuses and "succeeded" in statuses


def test_run_without_any_collectable_source_is_failed_and_skips_summary(h, fake):
    fake.search_results = 0
    fake.fail_urls = {link["url"] for link in LINKS}

    result = _run(h)

    assert result["status"] == "failed"
    assert "model" not in fake.kinds()


def test_budget_exhaustion_is_a_terminal_status(h, fake):
    result = _run(h, budget={"maxRequests": 0})

    assert result["status"] in TERMINAL_STATUSES - {"completed"}
    assert any(c.endswith("_reached") for c in result["controls"])


# --- saved success source counts and usage summary (Req 5.1-5.6, 12.3) -------------------


def test_saved_success_source_count_equals_run_sources_and_summary_ids(h, fake):
    result = _run(h)

    stored = research_store.list_info_sources(result["runId"])
    succeeded = [s for s in stored if s["status"] == "succeeded"]
    assert len(stored) == len(result["sources"]) == 6  # 3 links + 3 search results
    assert len(succeeded) == 6
    assert sorted(result["summary"]["sourceIds"]) == sorted(s["sourceId"] for s in succeeded)


def test_usage_summary_counts_requests_search_and_one_summary_call(h, fake):
    result = _run(h)

    usage = result["usage"]
    assert usage["searchCalls"] == 1
    assert usage["requests"] >= len(LINKS) + 1  # links + search + summary
    assert usage["inputChars"] > 0
    stored_run = research_store.get_research_run(result["runId"])
    assert stored_run["usage"] == usage
    assert fake.kinds().count("model") == 1


def test_cached_rerun_reuses_saved_run_without_new_provider_calls(h, fake):
    first = _run(h)
    calls_after_first = len(fake.order)

    second = _run(h)

    assert second["cacheHit"] is True and second["runId"] == first["runId"]
    assert len(fake.order) == calls_after_first


# --- current provenance / source count behavior (Req 3.6-3.7, 5.x) ------------------------


def test_draft_without_materials_has_no_provenance_or_source_count(de, fake):
    result = de.generate_draft({"title": "t"})

    assert "provenance" not in result
    assert "researchSourceIds" not in result
    assert "RESEARCH_CONTEXT" not in fake.prompts[-1]


def test_draft_provenance_source_count_is_the_real_unique_source_count(h, de, fake):
    run = _run(h)

    result = de.generate_draft({"title": "t", "researchRunIds": [run["runId"]]})

    sources = result["provenance"]["sources"]
    assert len(sources) == 6  # real count of the run's sources, not a fixed default
    assert len({s["sourceId"] for s in sources}) == len(sources)
    assert result["researchSourceIds"] == [s["sourceId"] for s in sources]


def test_current_run_sources_are_all_listed_even_when_summary_cites_one(h, de, fake):
    run = _run(h)
    cited = {sid for fact in run["summary"]["facts"] for sid in fact["sourceIds"]}

    result = de.generate_draft({"title": "t", "researchRunIds": [run["runId"]]})

    listed = {s["sourceId"] for s in result["provenance"]["sources"]}
    assert len(cited) < len(listed)  # Req 5.x will restrict this to sources actually used


def test_material_text_alone_is_rejected_and_creates_no_provenance(de, fake):
    """The `사용한 글 재료` panel can no longer be produced by pasted text (Req 3.6, 5.4)."""
    with pytest.raises(MablopError) as info:
        de.generate_draft({"title": "t", "materialText": PASTED})

    assert info.value.code == "bad_request"
    assert fake.prompts == []  # rejected before any model call


def test_material_text_over_limit_is_rejected(de):
    with pytest.raises(MablopError) as info:
        de.generate_draft({"title": "t", "materialText": "가" * 8001})
    assert info.value.code == "bad_request"

# --- UI / request surface for materialText (Req 3.6) --------------------------------------


def _read(relative):
    return (REPO / relative).read_text(encoding="utf-8")


def test_drafting_view_has_no_material_input_and_sends_run_ids():
    source = _read("frontend/src/views/DraftingView.tsx")

    assert "materialText" not in source and "setMaterialText" not in source
    assert "researchRunIds" in source


def test_result_view_hides_panel_without_sources_and_count_is_from_provenance():
    result_view = _read("frontend/src/views/ResultView.tsx")
    drafting_view = _read("frontend/src/views/DraftingView.tsx")

    assert "if (!sources.length) return null;" in result_view  # Req 5.4: no sources, no panel
    assert 'aria-label="사용한 글 재료"' in result_view
    assert "setProvenanceCount(draft.provenance?.sources?.length ?? 0)" in drafting_view
    assert not re.search(r"(\?\?|\|\|)\s*6\b", drafting_view + result_view)  # no hard-coded default count


def test_generate_draft_contract_accepts_run_ids_only():
    handler_source = _read("backend/handler.py")
    engine_source = _read("backend/drafting_engine.py")

    assert 'payload.get("materialText")' not in engine_source
    assert 'payload.get("researchRunId")' not in engine_source
    assert 'payload.get("researchRunIds")' in engine_source and "researchRunIds" not in handler_source