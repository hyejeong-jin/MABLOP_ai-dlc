"""Draft_Session store and Chat_Service (task 4.1; Req 6.2-6.6, 6.9, 9.3, 11.3).

moto S3 plus a fake provider only; no real provider or AWS call.
"""
import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

import chat_service
import draft_session_store as store
import s3store
import user_scope
from errors import MablopError

OTHER = "u_fedcba9876543210"
DRAFT_ID = "draft-abc"


class FakeProvider:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def __call__(self, request):
        self.calls.append(request)
        if self.fail:
            raise self.fail
        n = len(self.calls)
        return {
            "assistantMessage": f"reply {n}",
            "markdown": request["markdown"] + f"\n\nedit {n}: {request['message']}",
            "provider": "fake",
            "model": "fake-1",
        }


@pytest.fixture
def svc(s3_bucket):
    s3store.put_bytes(s3store.user_key(f"generated-posts/{DRAFT_ID}.md"), "# 제목\n본문".encode("utf-8"))
    fake = FakeProvider()
    chat_service.set_provider(fake)
    yield fake
    chat_service.set_provider(None)


def _create():
    return chat_service.create_draft_session({"draftId": DRAFT_ID}, None)


def _send(sid, text="더 간결하게", cid="c1", **extra):
    return chat_service.send_chat_turn({"sessionId": sid, "message": text, "clientTurnId": cid, **extra}, None)


def test_create_uses_existing_draft_as_initial_body(svc):
    out = _create()
    sid = out["session"]["sessionId"]
    assert out["markdown"] == "# 제목\n본문"
    assert out["session"]["latestTurnNo"] == 0 and out["turns"] == []
    assert s3store.user_key(f"chat/sessions/{sid}.json") in [o["key"] for o in s3store.list_keys(s3store.user_key("chat/"))]
    got = chat_service.get_draft_session({"sessionId": sid}, None)
    assert got["markdown"] == "# 제목\n본문"


def test_create_missing_draft_is_not_found(svc):
    with pytest.raises(MablopError) as err:
        chat_service.create_draft_session({"draftId": "nope"}, None)
    assert err.value.code == "not_found"


def test_turns_are_sequential_and_latest_body_is_last_output(svc):
    sid = _create()["session"]["sessionId"]
    first = _send(sid, "a", "c1")
    second = _send(sid, "b", "c2", expectedTurnNo=1)
    assert (first["turn"]["turnNo"], second["turn"]["turnNo"]) == (1, 2)
    snap = chat_service.get_draft_session({"sessionId": sid}, None)
    assert [t["turnNo"] for t in snap["turns"]] == [1, 2]
    assert snap["markdown"] == second["markdown"] and snap["markdown"].endswith("edit 2: b")
    assert snap["session"]["latestTurnNo"] == 2
    # the provider saw the previous latest body and history
    assert svc.calls[1]["markdown"] == first["markdown"] and len(svc.calls[1]["history"]) == 1
    assert second["turn"]["provider"] == "fake" and second["turn"]["status"] == "completed"


def test_stale_expected_turn_no_is_conflict_and_not_saved(svc):
    sid = _create()["session"]["sessionId"]
    _send(sid, "a", "c1")
    with pytest.raises(MablopError) as err:
        _send(sid, "b", "c2", expectedTurnNo=0)
    assert err.value.code == "conflict"
    assert chat_service.get_draft_session({"sessionId": sid}, None)["session"]["latestTurnNo"] == 1
    assert len(svc.calls) == 1


def test_same_client_turn_id_replays_without_second_provider_call(svc):
    sid = _create()["session"]["sessionId"]
    first = _send(sid, "a", "c1")
    again = _send(sid, "a", "c1")
    assert again["replayed"] is True and again["turn"] == first["turn"]
    assert len(svc.calls) == 1
    resumed = chat_service.resume_chat_turn({"sessionId": sid, "clientTurnId": "c1"}, None)
    assert resumed["turn"]["turnNo"] == 1 and resumed["markdown"] == first["markdown"]
    with pytest.raises(MablopError) as err:
        chat_service.resume_chat_turn({"sessionId": sid, "clientTurnId": "unknown"}, None)
    assert err.value.code == "not_found"


def test_provider_error_saves_nothing_and_keeps_previous_body(svc):
    sid = _create()["session"]["sessionId"]
    ok = _send(sid, "a", "c1")
    svc.fail = RuntimeError("boom secret-detail")
    with pytest.raises(MablopError) as err:
        _send(sid, "b", "c2")
    assert err.value.code == "provider_error" and "secret-detail" not in err.value.message
    snap = chat_service.get_draft_session({"sessionId": sid}, None)
    assert snap["session"]["latestTurnNo"] == 1 and snap["markdown"] == ok["markdown"]
    assert [t["clientTurnId"] for t in snap["turns"]] == ["c1"]
    svc.fail = None
    retry = _send(sid, "b", "c2")  # the same clientTurnId can be retried
    assert retry["turn"]["turnNo"] == 2


@pytest.mark.parametrize("bad", [{"assistantMessage": "x", "markdown": "  "}, {"markdown": "x"}, "text", None])
def test_unusable_provider_result_is_rejected_and_not_saved(svc, bad):
    sid = _create()["session"]["sessionId"]
    with pytest.raises(MablopError) as err:
        chat_service.send_chat_turn(
            {"sessionId": sid, "message": "m", "clientTurnId": "c1"}, None, provider=lambda r: bad
        )
    assert err.value.code == "provider_schema_invalid"
    assert chat_service.get_draft_session({"sessionId": sid}, None)["session"]["latestTurnNo"] == 0


def test_half_finished_commit_is_repaired_by_retry(svc, monkeypatch):
    sid = _create()["session"]["sessionId"]
    real = store.finalize_turn
    monkeypatch.setattr(store, "finalize_turn", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError):
        _send(sid, "a", "c1")
    monkeypatch.setattr(store, "finalize_turn", real)
    assert chat_service.get_draft_session({"sessionId": sid}, None)["session"]["latestTurnNo"] == 0
    out = _send(sid, "a", "c1")
    assert out["replayed"] is True and out["session"]["latestTurnNo"] == 1
    assert out["markdown"].endswith("edit 1: a") and len(svc.calls) == 1


@pytest.mark.parametrize(
    "extra", [{"message": ""}, {"message": "  "}, {"message": "x" * 4001}, {"clientTurnId": ""}, {"clientTurnId": "a/b"}]
)
def test_invalid_input_is_validation_error(svc, extra):
    sid = _create()["session"]["sessionId"]
    body = {"sessionId": sid, "message": "m", "clientTurnId": "c1", **extra}
    with pytest.raises(MablopError) as err:
        chat_service.send_chat_turn(body, None)
    assert err.value.code == "validation_error"


def test_other_users_session_is_not_found_everywhere(svc):
    sid = _create()["session"]["sessionId"]
    with user_scope.bind(OTHER):
        for call in (
            lambda: chat_service.get_draft_session({"sessionId": sid}, None),
            lambda: _send(sid),
            lambda: chat_service.resume_chat_turn({"sessionId": sid, "clientTurnId": "c1"}, None),
            lambda: chat_service.delete_draft_session({"sessionId": sid}, None),
        ):
            with pytest.raises(MablopError) as err:
                call()
            assert err.value.code == "not_found"
        assert chat_service.list_draft_sessions({}, None)["sessions"] == []
        with pytest.raises(MablopError):  # the owner's draft id is not usable either
            chat_service.create_draft_session({"draftId": DRAFT_ID}, None)
    assert len(svc.calls) == 0


@pytest.mark.parametrize("sid", ["../x", "a/b", "", None, 5, "a" * 65])
def test_malformed_session_id_is_not_found(svc, sid):
    with pytest.raises(MablopError) as err:
        chat_service.get_draft_session({"sessionId": sid}, None)
    assert err.value.code == "not_found"


def test_list_orders_newest_first_pages_and_hides_deleted(svc):
    ids = [_create()["session"]["sessionId"] for _ in range(3)]
    _send(ids[0], "touch", "c1")  # ids[0] becomes the most recently updated
    listed = chat_service.list_draft_sessions({"limit": 2}, None)
    assert listed["sessions"][0]["sessionId"] == ids[0] and listed["nextCursor"] == "2"
    rest = chat_service.list_draft_sessions({"limit": 2, "cursor": listed["nextCursor"]}, None)
    assert len(rest["sessions"]) == 1 and rest["nextCursor"] is None
    assert "markdown" not in listed["sessions"][0]
    chat_service.delete_draft_session({"sessionId": ids[1]}, None)
    assert ids[1] not in [s["sessionId"] for s in chat_service.list_draft_sessions({}, None)["sessions"]]
    with pytest.raises(MablopError):
        chat_service.get_draft_session({"sessionId": ids[1]}, None)


def test_session_keys_live_under_the_users_chat_prefix(svc, acting_user_id):
    sid = _create()["session"]["sessionId"]
    _send(sid, "a", "c1")
    keys = [o["key"] for o in s3store.list_keys(f"users/{acting_user_id}/chat/")]
    assert f"users/{acting_user_id}/chat/sessions/{sid}.json" in keys
    assert f"users/{acting_user_id}/chat/sessions/{sid}/latest.md" in keys
    assert f"users/{acting_user_id}/chat/sessions/{sid}/turns/1.json" in keys
    assert all(k.startswith(f"users/{acting_user_id}/chat/") for k in keys)


def test_default_provider_parser():
    parsed = chat_service.parse_provider_text("좋아요\n---MARKDOWN---\n# 새 본문\n내용")
    assert parsed == {"assistantMessage": "좋아요", "markdown": "# 새 본문\n내용"}
    with pytest.raises(MablopError):
        chat_service.parse_provider_text("no marker")


# Feature: ai-draft-development-chatbot, Property 6: turn numbers are 1..n and latest body is the last output
# **Validates: Requirements 6.2, 6.3, 6.4, 6.5**
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(st.text(alphabet="abc 가나다", min_size=1, max_size=20).filter(str.strip), min_size=1, max_size=5))
def test_turn_sequence_property(svc, messages):
    sid = _create()["session"]["sessionId"]  # a new session per example; sessions are independent
    last = None
    for i, m in enumerate(messages, 1):
        last = _send(sid, m, f"c{i}")
        assert last["turn"]["turnNo"] == i
    snap = chat_service.get_draft_session({"sessionId": sid}, None)
    assert [t["turnNo"] for t in snap["turns"]] == list(range(1, len(messages) + 1))
    assert snap["markdown"] == last["markdown"]
