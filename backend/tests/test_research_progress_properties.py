"""Task 3.2: property test for research progress monotonicity (Req 1.1-1.6)."""
import research
from hypothesis import given, settings, strategies as st

STAGES = list(research.PROGRESS_STAGES)
TERMINALS = set(research.PROGRESS_TERMINALS)

stage_event = st.tuples(st.just("advance"), st.sampled_from(STAGES + ["unknown", ""]))
finish_event = st.tuples(
    st.just("finish"),
    st.one_of(st.none(), st.sampled_from(["completed", "partial", "budget-exhausted", "budget_exhausted", "failed", "weird"])),
)
event_sequences = st.lists(st.one_of(stage_event, finish_event), max_size=30)


# Feature: ai-draft-development-chatbot, Property 1: 연구 진행은 단조 증가하며 정확히 하나의 종료 상태를 가진다
# **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6**
@settings(max_examples=200, deadline=None)
@given(event_sequences)
def test_progress_is_monotonic_with_single_terminal_state(sequence):
    emitted = []
    tracker = research.ProgressTracker(emitted.append)
    last_index = -1
    terminal_seen = None
    accepted = 0

    for kind, value in sequence:
        before = len(emitted)
        ok = tracker.advance(value) if kind == "advance" else tracker.finish(value)
        if terminal_seen is not None:
            assert not ok
            assert len(emitted) == before
            assert tracker.terminal == terminal_seen
            continue
        assert ok == (len(emitted) == before + 1)
        accepted += ok
        if tracker.stage is not None:
            index = STAGES.index(tracker.stage)
            assert index >= last_index
            last_index = index
        if kind == "finish":
            assert ok
            assert tracker.terminal in TERMINALS
            terminal_seen = tracker.terminal

    stage_indexes = [STAGES.index(e["stage"]) for e in emitted if e["type"] == "stage"]
    assert stage_indexes == sorted(set(stage_indexes))
    terminals = [e for e in emitted if e["type"] == "terminal"]
    assert len(terminals) == (1 if terminal_seen else 0)
    if terminals:
        assert emitted[-1] is terminals[0]
        assert terminals[0]["terminalStatus"] in TERMINALS
    assert [e["progressVersion"] for e in emitted] == list(range(1, len(emitted) + 1))
    assert len(emitted) == accepted
