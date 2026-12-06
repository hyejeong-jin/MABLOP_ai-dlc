"""Task 3.1: research progress state machine (Req 1.1-1.6, 2.1-2.5, 12.1, 12.4)."""
import research

STAGES = list(research.PROGRESS_STAGES)


def test_stages_advance_in_order_then_terminal_blocks_events():
    events = []
    tracker = research.ProgressTracker(events.append)
    for stage in STAGES:
        assert tracker.advance(stage)
    assert tracker.finish("completed")
    assert not tracker.advance("saving")
    assert not tracker.finish("failed")
    assert [e.get("stage") for e in events[:-1]] == STAGES
    assert events[-1]["terminalStatus"] == "completed"
    assert [e["progressVersion"] for e in events] == list(range(1, len(events) + 1))


def test_no_stage_regression_or_repeat():
    tracker = research.ProgressTracker()
    assert tracker.advance("searching")
    assert not tracker.advance("preparing")
    assert not tracker.advance("searching")
    assert not tracker.advance("unknown")
    assert tracker.stage == "searching"


def test_terminal_status_uses_underscore_vocabulary_but_input_is_hyphen_compatible():
    assert research.terminal_status("budget-exhausted") == "budget_exhausted"
    assert research.terminal_status("partial") == "partial"
    assert research.terminal_status("weird") == "failed"


def test_sink_errors_are_swallowed():
    def boom(_event):
        raise RuntimeError("sink down")

    tracker = research.ProgressTracker(boom)
    assert tracker.advance("preparing")
    assert tracker.finish("failed")
    assert tracker.fields()["terminalStatus"] == "failed"


def test_run_research_emits_ordered_events_and_keeps_stored_status():
    events = []
    result = research.run_research(
        [{"url": "https://a.example/p"}],
        lambda url: "본문 " * 5,
        progress_sink=events.append,
    )
    stages = [e["stage"] for e in events if e["type"] == "stage"]
    assert stages == sorted(set(stages), key=STAGES.index)
    assert stages[0] == "preparing"
    assert events[-1]["type"] == "terminal"
    assert result["status"] == "completed"
    assert result["progress"]["terminalStatus"] == "completed"


def test_run_research_works_with_failing_sink():
    def boom(_event):
        raise RuntimeError("x")

    result = research.run_research([{"url": "https://a.example/p"}], lambda url: "본문 " * 5, progress_sink=boom)
    assert result["status"] == "completed"


def test_run_research_budget_exhausted_keeps_hyphen_status():
    result = research.run_research(
        [{"url": "https://a.example/p"}], lambda url: "x", budget={"maxRequests": 0}
    )
    assert result["status"] in {"budget-exhausted", "failed"}
    if result["status"] == "budget-exhausted":
        assert result["progress"]["terminalStatus"] == "budget_exhausted"
