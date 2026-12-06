"""Property tests for Draft_Session ordering (task 4.4). moto S3 plus a fake provider only."""
import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

import chat_service
import s3store

DRAFT_ID = "draft-prop"


class FakeProvider:
    def __init__(self):
        self.calls = []

    def __call__(self, request):
        self.calls.append(request)
        n = len(self.calls)
        return {
            "assistantMessage": f"reply {n}",
            "markdown": f"# body {n}\n{request['message']}",
            "provider": "fake",
            "model": "fake-1",
        }


@pytest.fixture
def svc(s3_bucket):
    s3store.put_bytes(s3store.user_key(f"generated-posts/{DRAFT_ID}.md"), "# initial\nbody".encode("utf-8"))
    fake = FakeProvider()
    chat_service.set_provider(fake)
    yield fake
    chat_service.set_provider(None)


messages_st = st.lists(
    st.text(alphabet="abc 가나다", min_size=1, max_size=20).filter(str.strip), min_size=1, max_size=5
)
# Feature: ai-draft-development-chatbot, Property 6: Draft_Session turn 순서와 최신 본문은 일관된다
# **Validates: Requirements 6.2, 6.3, 6.4, 6.5**


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(messages=messages_st, read_order=st.permutations(["get", "resume", "list", "get", "resume"]), data=st.data())
def test_turn_numbers_and_latest_markdown_independent_of_read_order(svc, messages, read_order, data):
    sid = chat_service.create_draft_session({"draftId": DRAFT_ID}, None)["session"]["sessionId"]
    outputs = []
    for i, m in enumerate(messages, 1):
        out = chat_service.send_chat_turn({"sessionId": sid, "message": m, "clientTurnId": f"c{i}"}, None)
        assert out["turn"]["turnNo"] == i
        outputs.append(out["markdown"])
    n = len(messages)
    expected_turns = list(range(1, n + 1))

    baseline = chat_service.get_draft_session({"sessionId": sid}, None)
    for op in read_order:
        if op == "get":
            snap = chat_service.get_draft_session({"sessionId": sid}, None)
            assert snap == baseline
        elif op == "resume":
            k = data.draw(st.integers(1, n))
            res = chat_service.resume_chat_turn({"sessionId": sid, "clientTurnId": f"c{k}"}, None)
            assert res["turn"]["turnNo"] == k
            assert res["markdown"] == outputs[-1]
        else:
            listed = chat_service.list_draft_sessions({}, None)
            mine = [s for s in listed["sessions"] if s["sessionId"] == sid]
            assert len(mine) == 1 and mine[0]["latestTurnNo"] == n

    assert sorted(t["turnNo"] for t in baseline["turns"]) == expected_turns
    assert baseline["session"]["latestTurnNo"] == n
    assert baseline["markdown"] == outputs[-1]
