"""Task 1.2 baseline: streaming / fallback / interruption behavior before the streaming work.

Pins CURRENT behavior (Req 4.1-4.6, 12.1, 12.4). No real provider or AWS is used: S3 is moto,
the provider is an in-process fake that exposes both a delta iterator and a synchronous call.

Today there is no streaming endpoint, no Function URL adapter, no capability negotiation and no
request-id handling: ``generate-draft`` is one synchronous call. Tests named ``current_*`` assert
behavior the spec wants to change; later tasks must update them deliberately.
"""
import importlib
from pathlib import Path

import pytest

from errors import MablopError

REPO = Path(__file__).resolve().parents[2]
DELTAS = ["# 제목\n\n", "첫 문단 ", "![img-9] ", "둘째 문단\n"]
RAW = "".join(DELTAS)


class CutConnection(Exception):
    """Raised by the fake provider when the connection drops mid-stream."""


class FakeStreamProvider:
    """Yields Markdown deltas; the synchronous call returns the same text joined."""

    def __init__(self, deltas=DELTAS, cut_after=None, supports_streaming=True):
        self.deltas = list(deltas)
        self.cut_after = cut_after
        self.supports_streaming = supports_streaming
        self.sync_calls = 0

    def stream(self):
        if not self.supports_streaming:
            raise NotImplementedError("streaming unsupported")
        for i, delta in enumerate(self.deltas):
            if self.cut_after is not None and i >= self.cut_after:
                raise CutConnection("connection closed")
            yield delta

    def generate(self, prompt, model, *a, **kw):
        self.sync_calls += 1
        if self.cut_after is not None:
            raise CutConnection("connection closed")
        return "".join(self.deltas)


def accumulate(provider):
    """What a streaming client would show: deltas appended in arrival order, plus the cut reason."""
    shown, reason = "", None
    try:
        for delta in provider.stream():
            shown += delta
    except CutConnection as err:
        reason = str(err)
    except NotImplementedError:
        reason = "unsupported"
    return shown, reason


@pytest.fixture
def provider():
    return FakeStreamProvider()


@pytest.fixture
def de(monkeypatch, s3_bucket, signing_secret, provider):
    import s3store

    importlib.reload(s3store)
    monkeypatch.setenv("MABLOP_TEXT_MODEL", "test-model")
    import drafting_engine

    importlib.reload(drafting_engine)
    monkeypatch.setattr(drafting_engine, "_retrieve_chunks", lambda q: ["STYLE"])
    monkeypatch.setattr(drafting_engine, "_load_profile", lambda: {"tone": "t"})
    monkeypatch.setattr(drafting_engine.bedrock, "text_generate", lambda *a, **kw: provider.generate(*a, **kw))
    return drafting_engine


# --- streaming path vs synchronous completion vs saved Markdown (Req 4.1, 4.5, 12.4) -------


def test_accumulated_deltas_equal_raw_provider_text(provider):
    shown, reason = accumulate(provider)

    assert shown == RAW and reason is None


def test_current_saved_markdown_differs_from_accumulated_deltas_by_placeholder_normalization(de, provider):
    """No images were attached, so the out-of-range ![img-9] marker is removed on save.

    A streamed view would show it; the synchronous result and the stored draft do not. Req 4.5
    requires the final text to be settled so these are identical.
    """
    shown, _ = accumulate(provider)

    result = de.generate_draft({"title": "t", "imageKeys": []})
    saved = de.get_result({"id": result["draftId"]})["markdown"]

    assert "![img-9]" in shown
    assert result["markdown"] == saved  # sync completed == saved
    assert result["markdown"] != shown  # accumulated deltas != saved
    assert shown.replace("![img-9]", "") == result["markdown"]  # only the marker is dropped


def test_sync_completed_markdown_equals_saved_markdown_without_placeholders(de, monkeypatch):
    plain = FakeStreamProvider(deltas=["# 제목\n\n", "본문 하나\n", "본문 둘\n"])
    monkeypatch.setattr(de.bedrock, "text_generate", lambda *a, **kw: plain.generate(*a, **kw))

    shown, _ = accumulate(plain)
    result = de.generate_draft({"title": "t", "imageKeys": []})

    assert shown == result["markdown"] == de.get_result({"id": result["draftId"]})["markdown"]


# --- streaming unsupported / Function URL unavailable (Req 4.2, 4.3) ------------------------


def test_streaming_unsupported_provider_still_completes_synchronously(de, monkeypatch):
    plain = FakeStreamProvider(supports_streaming=False)
    monkeypatch.setattr(de.bedrock, "text_generate", lambda *a, **kw: plain.generate(*a, **kw))

    shown, reason = accumulate(plain)
    result = de.generate_draft({"title": "t", "imageKeys": []})

    assert (shown, reason) == ("", "unsupported")
    assert result["markdown"].startswith("# 제목") and plain.sync_calls == 1


def test_streaming_lives_in_a_separate_adapter_and_the_sync_dispatch_is_unchanged():
    """Task 3.3 (deliberate update): stream actions exist only in the separate Function URL adapter.

    The sync API Lambda dispatch keeps the completed-JSON contract and never serves stream actions.
    """
    import handler
    import streaming_adapter

    assert (REPO / "backend" / "streaming_adapter.py").exists()
    assert (REPO / "backend" / "streaming_handler.py").exists()
    assert set(streaming_adapter.STREAM_ACTIONS) == {"stream-draft", "stream-chat-turn"}
    assert "stream-draft" not in handler.DISPATCH
    assert "stream-chat-turn" not in handler.DISPATCH
    assert streaming_adapter.CAPABILITIES_ACTION not in handler.DISPATCH


def test_current_sync_generate_draft_result_has_no_streaming_or_fallback_markers(de):
    """Sync contract stays a plain completed JSON (task 3.3 keeps it unchanged)."""
    result = de.generate_draft({"title": "t", "imageKeys": []})

    for key in ("streaming", "streamUrl", "fallback", "streamingFallback", "requestId", "interrupted"):
        assert key not in result


# --- mid-connection cut (Req 4.4, 12.1) -----------------------------------------------------


def test_cut_stream_keeps_partial_deltas_and_reports_the_reason():
    cut = FakeStreamProvider(cut_after=2)

    shown, reason = accumulate(cut)

    assert shown == "".join(DELTAS[:2]) and reason == "connection closed"


def test_current_provider_cut_saves_nothing_and_returns_no_partial_draft(de, monkeypatch):
    cut = FakeStreamProvider(cut_after=2)
    monkeypatch.setattr(de.bedrock, "text_generate", lambda *a, **kw: cut.generate(*a, **kw))

    with pytest.raises(CutConnection):
        de.generate_draft({"title": "t", "imageKeys": []}, tier=de.TIER_QUALITY)

    with pytest.raises(MablopError) as info:
        de.get_result({"id": "draft-never-created"})
    assert info.value.code == "not_found"


# --- save failure (Req 4.4, 4.6) ------------------------------------------------------------


def test_current_save_failure_raises_and_no_draft_is_readable(de, monkeypatch):
    real_put = de.s3store.put_bytes

    def boom(*a, **kw):
        raise RuntimeError("s3 put failed")

    monkeypatch.setattr(de.s3store, "put_bytes", boom)

    with pytest.raises(RuntimeError):
        de.generate_from_prompt("p", 0, draft_id="d-fail", title="t")

    monkeypatch.setattr(de.s3store, "put_bytes", real_put)
    with pytest.raises(MablopError) as info:
        de.get_result({"id": "d-fail"})  # nothing was stored; model text is lost to the caller
    assert info.value.code == "not_found"


def test_retry_with_same_draft_id_after_save_failure_is_idempotent(de, monkeypatch, provider):
    real_put = de.s3store.put_bytes
    state = {"fail": True}

    def flaky(key, data, **kw):
        if state["fail"]:
            raise RuntimeError("s3 put failed")
        return real_put(key, data, **kw)

    monkeypatch.setattr(de.s3store, "put_bytes", flaky)
    with pytest.raises(RuntimeError):
        de.generate_from_prompt("p", 0, draft_id="d-retry", title="t")

    state["fail"] = False
    first = de.generate_from_prompt("p", 0, draft_id="d-retry", title="t")
    again = de.generate_from_prompt("p", 0, draft_id="d-retry", title="t")

    assert first["draftId"] == again["draftId"] == "d-retry"
    assert de.get_result({"id": "d-retry"})["markdown"] == first["markdown"]
    assert provider.sync_calls == 3  # every retry calls the provider again (no result reuse)


# --- duplicate request id / retry outcome (Req 4.6) ------------------------------------------


def test_current_duplicate_request_id_is_ignored_by_the_sync_service_only(de, provider):
    """Idempotency lives in the stream adapter (see test_streaming_adapter); the sync service is unchanged."""
    body = {"title": "t", "imageKeys": [], "requestId": "req-1"}

    first = de.generate_draft(dict(body))
    second = de.generate_draft(dict(body))

    assert first["draftId"] != second["draftId"]  # no dedupe by requestId
    assert first["markdown"] == second["markdown"]
    assert provider.sync_calls == 2  # provider is called (and billed) twice
    assert "requestId" not in first and "requestId" not in second


def test_current_retry_after_provider_failure_succeeds_once_without_leftovers(de, monkeypatch):
    flaky = FakeStreamProvider()
    attempts = {"n": 0}

    def gen(*a, **kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise CutConnection("connection closed")
        return flaky.generate(*a, **kw)

    monkeypatch.setattr(de.bedrock, "text_generate", gen)

    with pytest.raises(CutConnection):
        de.generate_draft({"title": "t", "imageKeys": [], "requestId": "req-2"})
    ok = de.generate_draft({"title": "t", "imageKeys": [], "requestId": "req-2"})

    assert attempts["n"] == 2
    assert de.get_result({"id": ok["draftId"]})["markdown"] == ok["markdown"]
