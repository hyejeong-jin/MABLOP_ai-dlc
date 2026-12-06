"""Task 3.4: streaming equivalence property test (Req 4.2-4.5).

S3 is moto and providers are in-process fakes; no AWS or real provider is used.
"""
import importlib
import itertools
import json
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import access_controller

ORIGIN = "https://app.example.com"

# Provider output pieces: arbitrary text (no surrogates), plus markdown/placeholder-looking fragments.
_chunk = st.one_of(
    st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=40),
    st.sampled_from(["# 제목\n\n", "![img-1] ", "\n\n", "**굵게** ", "- 항목\n", "![img-", "]"]),
)
_chunks = st.lists(_chunk, min_size=1, max_size=12)


class _Source:
    supports_stream = True
    provider, model = "fake", "m"

    def __init__(self, chunks):
        self._chunks = list(chunks)

    def deltas(self):
        yield from self._chunks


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
    monkeypatch.setenv("MABLOP_STREAM_ALLOWED_ORIGINS", ORIGIN)
    monkeypatch.setenv("MABLOP_MAX_RATE", "100000")  # many generated examples share one fixture
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda q: ["STYLE"])
    monkeypatch.setattr(drafting_engine, "_load_profile", lambda: {"tone": "t"})
    provider_text = {"value": ""}
    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", lambda *a, **k: provider_text["value"])
    member = create_user("member1")
    token = make_session_token(member["userId"])
    counter = itertools.count()

    def stream(chunks):
        streaming_adapter.set_stream_source("draft", lambda *a: _Source(chunks))
        body = {"action": "stream-draft", "title": "t", "imageKeys": [], "requestId": f"req-{next(counter)}"}
        event = {"headers": {"X-Mablop-Token": token, "Origin": ORIGIN}, "body": json.dumps(body),
                 "requestContext": {"http": {"method": "POST"}}}
        resp = streaming_handler.handler(event)
        return [json.loads(x) for x in resp["body"].split("\n") if x.strip()]

    def sync_fallback(raw):
        """The existing sync generate-draft action with the same provider text."""
        provider_text["value"] = raw
        resp = handler.handler(
            {"headers": {"X-Mablop-Token": token}, "body": json.dumps({"action": "generate-draft", "title": "t", "imageKeys": []})}
        )
        return json.loads(resp["body"])

    def saved_markdown(draft_id):
        import user_scope

        with user_scope.bind(member["userId"]):
            return drafting_engine.get_result({"id": draft_id})["markdown"]

    yield SimpleNamespace(
        stream=stream, sync_fallback=sync_fallback, saved_markdown=saved_markdown, engine=drafting_engine
    )
    streaming_adapter.set_stream_source("draft", None)


# Feature: ai-draft-development-chatbot, Property 4: streaming과 fallback은 같은 최종 Markdown을 확정한다
# **Validates: Requirements 4.2, 4.3, 4.4, 4.5**
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(chunks=_chunks)
def test_streaming_and_sync_fallback_settle_on_the_same_markdown(env, chunks):
    joined = "".join(chunks)
    expected = env.engine.normalize_placeholders(joined, 0, captions={})

    events = env.stream(chunks)
    assert all("event" in e for e in events), events
    deltas = [e["text"] for e in events if e["event"] == "draft.delta"]
    final = events[-1]
    assert final["event"] == "draft.completed" and final["status"] == "completed"

    # joined streaming deltas == provider output; normalized, they are the final Markdown
    assert "".join(deltas) == joined
    assert final["result"]["markdown"] == expected
    # the saved Draft Markdown is the same text the stream settled on
    assert env.saved_markdown(final["result"]["draftId"]) == expected

    # the synchronous fallback for the same provider output yields the same final/saved Markdown
    fallback = env.sync_fallback(joined)
    assert fallback["markdown"] == expected
    assert env.saved_markdown(fallback["draftId"]) == expected
