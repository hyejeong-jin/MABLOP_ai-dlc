"""Task 3.3: draft streaming settles on the saved Markdown (Req 4.2-4.6, 12.4). moto S3 + fake provider."""
import importlib
import json

import pytest

import access_controller
import user_scope

RAW = "# 제목\n\n첫 문단 ![img-9] 둘째 문단\n"


class Source:
    def __init__(self, chunks, supports_stream=True, cut_after=None):
        self.chunks, self.supports_stream, self.cut_after = chunks, supports_stream, cut_after

    def deltas(self):
        for i, chunk in enumerate(self.chunks):
            if self.cut_after is not None and i >= self.cut_after:
                raise ConnectionError("cut")
            yield chunk


@pytest.fixture
def env(monkeypatch, s3_bucket, signing_secret, create_user, make_session_token):
    import s3store

    importlib.reload(s3store)
    importlib.reload(access_controller)
    import drafting_engine
    import handler
    import streaming_adapter
    import streaming_handler

    importlib.reload(handler)
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda q: ["STYLE"])
    monkeypatch.setattr(drafting_engine, "_load_profile", lambda: {"tone": "t"})
    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", lambda *a, **k: RAW)
    member = create_user("member1")
    token = make_session_token(member["userId"])

    def stream(request_id):
        body = {"action": "stream-draft", "title": "t", "imageKeys": [], "requestId": request_id}
        resp = streaming_handler.handler({"headers": {"X-Mablop-Token": token}, "body": json.dumps(body)})
        return [json.loads(x) for x in resp["body"].splitlines()]

    def saved(draft_id):
        with user_scope.bind(member["userId"]):
            return drafting_engine.get_result({"id": draft_id})["markdown"]

    yield type("Env", (), {"stream": staticmethod(stream), "saved": staticmethod(saved), "adapter": streaming_adapter,
                           "de": drafting_engine, "member": member})
    streaming_adapter.set_stream_source("draft", None)


@pytest.mark.parametrize("cuts", [[RAW], [RAW[:3], RAW[3:9], RAW[9:]], list(RAW)])
def test_any_chunking_settles_on_the_same_saved_markdown(env, cuts):
    env.adapter.set_stream_source("draft", lambda *a: Source(cuts))
    lines = env.stream("req-chunks-" + str(len(cuts)))

    assert "".join(e["text"] for e in lines if e["event"] == "draft.delta") == RAW
    final = lines[-1]["result"]
    assert final["markdown"] == env.saved(final["draftId"])
    assert "![img-9]" not in final["markdown"]  # the shown deltas still had it; the settled body does not


def test_sync_fallback_and_streamed_result_have_the_same_markdown(env):
    env.adapter.set_stream_source("draft", lambda *a: Source([RAW], supports_stream=False))
    fallback = env.stream("req-sync")[-1]["result"]["markdown"]
    env.adapter.set_stream_source("draft", lambda *a: Source([RAW[:7], RAW[7:]]))
    streamed = env.stream("req-streamed")[-1]["result"]["markdown"]

    assert fallback == streamed


def test_interrupted_stream_saves_no_draft_and_final_retry_creates_exactly_one(env):
    env.adapter.set_stream_source("draft", lambda *a: Source([RAW[:5], RAW[5:]], cut_after=1))
    cut = env.stream("req-cut")
    assert cut[-1]["event"] == "draft.interrupted" and cut[-1]["retryable"] is True

    with user_scope.bind(env.member["userId"]):
        assert env.de.draft_history.list_drafts({}, None)["drafts"] == []

    env.adapter.set_stream_source("draft", lambda *a: Source([RAW]))
    done = env.stream("req-cut")[-1]
    env.stream("req-cut")  # duplicate delivery replays instead of generating again
    with user_scope.bind(env.member["userId"]):
        drafts = env.de.draft_history.list_drafts({}, None)["drafts"]
    assert done["event"] == "draft.completed" and len(drafts) == 1
