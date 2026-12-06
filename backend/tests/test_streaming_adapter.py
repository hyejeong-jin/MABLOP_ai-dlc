"""Task 3.3: streaming Function URL adapter (Req 4.1-4.6, 6.4, 12.1, 12.4).

Session_Token, CORS allowlist, requestId, idempotency, capability negotiation, delta order, mid-stream
cut and the sync service reuse. S3 is moto, providers are in-process fakes; no AWS or real provider.
"""
import importlib
import json
from types import SimpleNamespace

import pytest

import access_controller
import chat_service

DELTAS = ["# 제목\n\n", "첫 문단 ", "![img-9] ", "둘째 문단\n"]
ORIGIN = "https://app.example.com"


class FakeSource:
    def __init__(self, deltas=DELTAS, supports_stream=True, cut_after=None, on_cut=None):
        self.deltas_list, self.supports_stream = list(deltas), supports_stream
        self.cut_after, self.on_cut = cut_after, on_cut
        self.provider, self.model = "fake", "m"

    def deltas(self):
        for i, delta in enumerate(self.deltas_list):
            if self.cut_after is not None and i >= self.cut_after:
                if self.on_cut:
                    self.on_cut()
                raise ConnectionError("connection closed")
            yield delta


@pytest.fixture
def api(monkeypatch, s3_bucket, signing_secret, create_user, make_session_token):
    import s3store

    importlib.reload(s3store)
    importlib.reload(access_controller)
    import handler
    import drafting_engine
    import streaming_adapter
    import streaming_handler

    importlib.reload(handler)
    monkeypatch.setenv("MABLOP_STREAM_ALLOWED_ORIGINS", ORIGIN)
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda q: ["STYLE"])
    monkeypatch.setattr(drafting_engine, "_load_profile", lambda: {"tone": "t"})
    sync_calls = []

    def text_generate(prompt, model, *a, **kw):
        sync_calls.append(model)
        return "".join(DELTAS)

    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", text_generate)
    member = create_user("member1")
    other = create_user("other1")
    token = make_session_token(member["userId"])

    def call(body, tok=token, origin=ORIGIN, method="POST"):
        headers = {"X-Mablop-Token": tok} if tok else {}
        if origin:
            headers["Origin"] = origin
        event = {"headers": headers, "body": json.dumps(body), "requestContext": {"http": {"method": method}}}
        resp = streaming_handler.handler(event)
        lines = [json.loads(x) for x in resp["body"].splitlines() if x.strip()]
        return resp["statusCode"], resp["headers"], lines

    yield SimpleNamespace(
        call=call, sync_calls=sync_calls, member=member, other=other, token=token,
        other_token=make_session_token(other["userId"]), adapter=streaming_adapter, handler=handler,
        handler_mod=streaming_handler, s3store=s3store,
    )
    streaming_adapter.set_stream_source("draft", None)
    streaming_adapter.set_stream_source("chat", None)
    chat_service.set_provider(None)


def draft_body(request_id="req-1", **extra):
    return {"action": "stream-draft", "title": "t", "imageKeys": [], "requestId": request_id, **extra}


def names(lines):
    return [e["event"] for e in lines]


# --- capability negotiation / fallback ------------------------------------------------------


def test_capabilities_report_backend_and_provider_streaming(api, monkeypatch):
    status, _, lines = api.call({"action": "stream-capabilities"})
    assert status == 200 and lines[0]["protocol"] == "ndjson-v1" and lines[0]["streaming"] is True
    assert lines[0]["providerStreaming"] == []
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    assert api.call({"action": "stream-capabilities"})[2][0]["providerStreaming"] == ["draft"]
    monkeypatch.setenv("DRAFT_STREAMING_ENABLED", "0")
    caps = api.call({"action": "stream-capabilities"})[2][0]
    assert caps["streaming"] is False and caps["providerStreaming"] == []


def test_stream_draft_sends_deltas_in_order_then_settles_on_saved_markdown(api):
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    status, headers, lines = api.call(draft_body())

    assert status == 200 and headers["content-type"].startswith("application/x-ndjson")
    assert names(lines) == ["draft.started"] + ["draft.delta"] * 4 + ["draft.completed"]
    assert lines[0]["streaming"] is True
    assert [e["seq"] for e in lines[1:5]] == [1, 2, 3, 4]
    assert "".join(e["text"] for e in lines[1:5]) == "".join(DELTAS)
    final = lines[-1]
    assert final["status"] == "completed"
    import user_scope

    with user_scope.bind(api.member["userId"]):
        saved = api.handler.drafting_engine.get_result({"id": final["result"]["draftId"]})["markdown"]
    assert final["result"]["markdown"] == saved
    assert api.sync_calls == []  # the streamed text was reused; the provider was not called twice


def test_provider_without_streaming_gets_started_false_and_one_completed_result(api):
    api.adapter.set_stream_source("draft", lambda *a: FakeSource(supports_stream=False))
    _, _, lines = api.call(draft_body())

    assert names(lines) == ["draft.started", "draft.completed"]
    assert lines[0]["streaming"] is False and lines[1]["status"] == "completed"
    assert len(api.sync_calls) == 1


def test_backend_flag_off_never_sends_deltas_even_if_provider_streams(api, monkeypatch):
    monkeypatch.setenv("DRAFT_STREAMING_ENABLED", "off")
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    _, _, lines = api.call(draft_body())

    assert "draft.delta" not in names(lines) and lines[0]["streaming"] is False
    assert lines[-1]["event"] == "draft.completed"


def test_stream_sync_results_equal_streamed_final_markdown(api):
    sync = api.handler.handler(
        {"headers": {"X-Mablop-Token": api.token}, "body": json.dumps({"action": "generate-draft", "title": "t", "imageKeys": []})}
    )
    sync_markdown = json.loads(sync["body"])["markdown"]
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    streamed = api.call(draft_body())[2][-1]["result"]["markdown"]

    assert streamed == sync_markdown


# --- mid-stream cut (Req 4.4, 12.1) ---------------------------------------------------------


def test_cut_without_saved_result_is_stream_interrupted_and_retryable(api):
    api.adapter.set_stream_source("draft", lambda *a: FakeSource(cut_after=2))
    _, _, lines = api.call(draft_body())

    assert names(lines) == ["draft.started", "draft.delta", "draft.delta", "draft.interrupted"]
    last = lines[-1]
    assert (last["status"], last["retryable"], last["lastSeq"]) == ("stream_interrupted", True, 2)
    assert "markdown" not in json.dumps(last)

    # the same requestId can be retried and completes normally
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    assert api.call(draft_body())[2][-1]["event"] == "draft.completed"


def test_cut_with_saved_result_is_completed_with_fallback(api):
    def save_elsewhere():
        api.s3store.put_json(
            api.adapter._record_key("draft", "req-1"),
            {"status": "completed", "result": {"draftId": "draft-saved", "markdown": "SAVED"}},
        )

    api.adapter.set_stream_source("draft", lambda *a: FakeSource(cut_after=1, on_cut=save_elsewhere))
    _, _, lines = api.call(draft_body())

    final = lines[-1]
    assert final["event"] == "draft.completed" and final["status"] == "completed_with_fallback"
    assert final["result"]["markdown"] == "SAVED"


def test_save_failure_after_stream_is_interrupted_and_leaves_nothing_claimed(api, monkeypatch):
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    real_put = api.handler.drafting_engine.s3store.put_bytes
    monkeypatch.setattr(api.handler.drafting_engine.s3store, "put_bytes", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("s3")))
    _, _, lines = api.call(draft_body())
    assert lines[-1]["event"] == "draft.interrupted" and lines[-1]["retryable"] is True

    monkeypatch.setattr(api.handler.drafting_engine.s3store, "put_bytes", real_put)
    assert api.call(draft_body())[2][-1]["event"] == "draft.completed"


# --- auth, CORS, request id, idempotency ----------------------------------------------------


def test_missing_or_bad_token_is_401_without_any_event(api):
    status, _, lines = api.call(draft_body(), tok=None)
    assert status == 401 and lines[0]["error"]["code"] == "unauthorized"
    assert api.call(draft_body(), tok="bad.token")[0] == 401


def test_cors_allowlist_and_preflight(api):
    status, headers, lines = api.call(draft_body(), origin="https://evil.example")
    assert status == 403 and "access-control-allow-origin" not in headers

    status, headers, _ = api.call(draft_body(), origin=ORIGIN)
    assert status == 200 and headers["access-control-allow-origin"] == ORIGIN

    status, headers, lines = api.call({}, origin=ORIGIN, method="OPTIONS")
    assert status == 204 and lines == [] and "x-mablop-token" in headers["access-control-allow-headers"]
    assert api.call({}, origin="https://evil.example", method="OPTIONS")[0] == 403


@pytest.mark.parametrize("request_id", [None, "", "bad id", "x" * 65, 7])
def test_request_id_is_required_and_validated(api, request_id):
    body = draft_body()
    body["requestId"] = request_id
    status, _, lines = api.call(body)
    assert status == 400 and lines[0]["error"]["code"] == "validation_error"


def test_unknown_stream_action_and_admin_are_rejected(api, create_user, make_session_token):
    assert api.call({"action": "stream-other", "requestId": "r"})[0] == 400
    admin = create_user("admin1", role="admin")
    assert api.call(draft_body(), tok=make_session_token(admin["userId"]))[0] == 403


def test_duplicate_request_id_replays_completed_result_without_new_provider_call(api):
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    first = api.call(draft_body())[2][-1]["result"]
    again = api.call(draft_body())[2]

    assert names(again) == ["draft.started", "draft.completed"]
    assert again[0]["replayed"] is True and again[-1]["result"] == first
    assert api.sync_calls == []


def test_in_progress_request_id_is_409_conflict_and_other_user_is_independent(api):
    import time
    import user_scope

    with user_scope.bind(api.member["userId"]):
        api.s3store.put_json_if_absent(
            api.adapter._record_key("draft", "req-1"), {"status": "pending", "startedAt": time.time()}
        )
    status, _, lines = api.call(draft_body())
    assert status == 409 and lines[0]["error"]["code"] == "conflict" and lines[0]["error"]["retryable"] is True

    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    assert api.call(draft_body(), tok=api.other_token)[2][-1]["event"] == "draft.completed"


def test_stream_handler_writes_events_incrementally_after_start(api):
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    order = []
    event = {"headers": {"X-Mablop-Token": api.token}, "body": json.dumps(draft_body())}
    meta = api.handler_mod.stream_handler(
        event, lambda b: order.append(json.loads(b)["event"]), start=lambda s, h: order.append(("start", s))
    )

    assert order[0] == ("start", 200) and order[1] == "draft.started" and order[-1] == "draft.completed"
    assert meta["statusCode"] == 200


def test_closed_consumer_after_save_keeps_the_result_replayable(api):
    api.adapter.set_stream_source("draft", lambda *a: FakeSource())
    seen = []

    def write(chunk):
        seen.append(json.loads(chunk)["event"])
        if seen[-1] == "draft.delta":
            raise BrokenPipeError("client gone")

    with pytest.raises(BrokenPipeError):
        api.handler_mod.stream_handler({"headers": {"X-Mablop-Token": api.token}, "body": json.dumps(draft_body())}, write)
    # closed mid-stream before anything was saved: the same requestId is retried cleanly (no 409)
    assert api.call(draft_body())[2][-1]["event"] == "draft.completed"


# --- chat turn ------------------------------------------------------------------------------


def _session(api):
    api.s3store.put_bytes(f"users/{api.member['userId']}/generated-posts/draft-xyz.md", b"# T")
    created = api.handler.handler(
        {"headers": {"X-Mablop-Token": api.token}, "body": json.dumps({"action": "create-draft-session", "draftId": "draft-xyz"})}
    )
    return json.loads(created["body"])["session"]["sessionId"]


def test_stream_chat_turn_streams_then_saves_turn_once(api, monkeypatch):
    sid = _session(api)
    raw = "수정했어요\n---MARKDOWN---\n# T 수정"
    parts = [raw[:5], raw[5:20], raw[20:]]
    api.adapter.set_stream_source("chat", lambda *a: FakeSource(deltas=parts))
    chat_service.set_provider(lambda request: pytest.fail("provider must not be called twice"))
    body = {"action": "stream-chat-turn", "sessionId": sid, "message": "고쳐줘", "clientTurnId": "c1"}

    _, _, lines = api.call(body)

    assert names(lines) == ["chat.started", "chat.delta", "chat.delta", "chat.delta", "chat.completed"]
    assert "".join(e["text"] for e in lines[1:4]) == raw
    result = lines[-1]["result"]
    assert result["markdown"] == "# T 수정" and result["turn"]["turnNo"] == 1

    again = api.call(body)[2]
    assert again[-1]["result"] == result and again[0]["replayed"] is True
