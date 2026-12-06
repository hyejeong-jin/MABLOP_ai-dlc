"""Streaming Function URL adapter (ai-draft-development-chatbot task 3.3; Req 4.1-4.6, 6.4, 12.1, 12.4).

The synchronous ``generate-draft`` / ``send-chat-turn`` JSON contracts in handler.py are untouched.
This module adds the separate ``stream-draft`` / ``stream-chat-turn`` actions. It only moves state
and text fragments: authentication and the Grant gate are the existing access_controller, the final
result comes from the existing sync service, and the saved Markdown is the single source of truth.

Protocol (NDJSON, one JSON object per line, ``<kind>`` is ``draft`` or ``chat``):
  <kind>.started      {requestId, streaming}          streaming is true only when backend AND provider support it
  <kind>.delta        {requestId, seq, text}          only when streaming; in provider order
  <kind>.completed    {requestId, status, result}     status completed | completed_with_fallback;
                                                      result.markdown is the SAVED Markdown (settle the view on it)
  <kind>.interrupted  {requestId, status:"stream_interrupted", retryable, reason, lastSeq}

Idempotency: one record per (kind, requestId) under the acting user's prefix. A completed record is
replayed without a provider call; a fresh pending record answers 409 conflict.
"""
import json
import os
import re
import time

import access_controller
import errors
import s3store
import user_scope
from errors import MablopError

STREAM_ACTIONS = {"stream-draft": "generate-draft", "stream-chat-turn": "send-chat-turn"}
CAPABILITIES_ACTION = "stream-capabilities"
PROTOCOL = "ndjson-v1"
ALLOWED_ORIGINS_ENV = "MABLOP_STREAM_ALLOWED_ORIGINS"
ENABLED_ENV = "DRAFT_STREAMING_ENABLED"  # design feature flag; anything but 0/false/off enables
PENDING_TTL_SECONDS = 900
NDJSON = "application/x-ndjson; charset=utf-8"

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_NOT_RETRYABLE = frozenset(
    {"validation_error", "bad_request", "forbidden", "unauthorized", "quota_exceeded", "not_found", "body_too_large"}
)

# kind ("draft" | "chat") -> factory(kind, body, ctx) -> source or None.
# A source exposes `supports_stream` (bool) and `deltas()` (iterator of str); chat sources may also
# expose `provider` / `model` strings. No factory means the provider cannot stream (sync fallback).
_source_factories = {}


def set_stream_source(kind: str, factory) -> None:
    """Register (or clear with None) the provider stream source factory for a kind."""
    if factory is None:
        _source_factories.pop(kind, None)
    else:
        _source_factories[kind] = factory


def backend_streaming_enabled() -> bool:
    return os.environ.get(ENABLED_ENV, "1").strip().lower() not in ("0", "false", "off", "no")


# --- CORS ----------------------------------------------------------------------------------


def _header(headers, name):
    for key, value in (headers or {}).items():
        if key.lower() == name.lower():
            return value
    return None


def _allowed_origins() -> set:
    return {o.strip() for o in os.environ.get(ALLOWED_ORIGINS_ENV, "").split(",") if o.strip()}


def cors_headers(headers) -> dict:
    """CORS headers for an allowed Origin; raise forbidden for any other browser Origin.

    A request without an Origin header is not a browser cross-origin call and carries no CORS headers.
    """
    origin = _header(headers, "Origin")
    if origin is None:
        return {}
    if origin not in _allowed_origins():
        raise MablopError("forbidden", "허용되지 않은 출처입니다.")
    return {
        "access-control-allow-origin": origin,
        "access-control-allow-headers": "content-type,x-mablop-token",
        "access-control-allow-methods": "POST,OPTIONS",
        "vary": "Origin",
    }


# --- idempotency records -------------------------------------------------------------------


def _record_key(kind: str, request_id: str) -> str:
    return s3store.user_key(f"stream-requests/{kind}/{request_id}.json")


def _read_record(kind, request_id):
    found = s3store.read_json_optional(_record_key(kind, request_id))
    return found[0] if found is not None and isinstance(found[0], dict) else None


def _claim(kind, request_id) -> None:
    """Create the pending record, or raise conflict while another run is in progress."""
    pending = {"status": "pending", "startedAt": time.time()}
    if s3store.put_json_if_absent(_record_key(kind, request_id), pending):
        return
    existing = _read_record(kind, request_id)
    stale = existing is not None and existing.get("status") == "pending" and (
        time.time() - float(existing.get("startedAt", 0)) > PENDING_TTL_SECONDS
    )
    if stale:
        s3store.put_json(_record_key(kind, request_id), pending)
        return
    raise MablopError("conflict", "같은 요청이 처리 중입니다. 잠시 후 같은 requestId로 다시 확인하세요.")


def _complete(kind, request_id, result) -> None:
    s3store.put_json(_record_key(kind, request_id), {"status": "completed", "completedAt": time.time(), "result": result})


def _release(kind, request_id) -> None:
    try:
        s3store.delete(_record_key(kind, request_id))
    except Exception:  # noqa: BLE001 - a stale pending record expires by TTL
        pass


def _saved_result(kind, body, ctx, request_id):
    """The completed result saved for this request, or None."""
    record = _read_record(kind, request_id)
    if record is not None and record.get("status") == "completed" and isinstance(record.get("result"), dict):
        return record["result"]
    if kind == "chat":
        import chat_service

        try:
            return chat_service.resume_chat_turn(body, ctx)
        except Exception:  # noqa: BLE001 - nothing saved
            return None
    return None


# --- request preparation -------------------------------------------------------------------


class Prepared:
    def __init__(self, kind, request_id, body, ctx, sync_action, cors):
        self.kind, self.request_id, self.body, self.ctx = kind, request_id, body, ctx
        self.sync_action, self.cors = sync_action, cors


def _event(kind, name, request_id, **fields):
    return {"event": f"{kind}.{name}", "requestId": request_id, **fields}


def _decode(event) -> str:
    import base64

    body = event.get("body")
    if body is None:
        return ""
    return base64.b64decode(body).decode("utf-8") if event.get("isBase64Encoded") else body


def capabilities() -> dict:
    return {
        "protocol": PROTOCOL,
        "streaming": backend_streaming_enabled(),
        "actions": sorted(STREAM_ACTIONS),
        "providerStreaming": sorted(k for k in _source_factories) if backend_streaming_enabled() else [],
    }


def prepare(event: dict, headers: dict):
    """Validate CORS-independent request parts. Returns ("capabilities", None) or ("run", Prepared)."""
    cors = cors_headers(headers)
    raw = _decode(event)
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        raise MablopError("bad_request", "body must be JSON") from None
    if not isinstance(body, dict):
        raise MablopError("bad_request", "body must be a JSON object")
    action = body.get("action")
    if action == CAPABILITIES_ACTION:
        return "capabilities", cors
    sync_action = STREAM_ACTIONS.get(action)
    if sync_action is None:
        raise MablopError("bad_request", f"unknown action: {action!r}")
    kind = "draft" if action == "stream-draft" else "chat"
    # Authenticate and gate exactly like the sync action: same checks, same Grant rules.
    sync_body = {k: v for k, v in body.items() if k not in ("stream", "streaming")}
    sync_body["action"] = sync_action
    sync_raw = json.dumps(sync_body)
    ctx = access_controller.check_request(headers, sync_raw)
    ctx = access_controller.authorize(ctx, sync_body)
    request_id = body.get("requestId")
    if request_id is None and kind == "chat":
        request_id = body.get("clientTurnId")
    if not isinstance(request_id, str) or _REQUEST_ID_RE.fullmatch(request_id) is None:
        raise MablopError("validation_error", "requestId is required")
    return "run", Prepared(kind, request_id, sync_body, ctx, sync_action, cors)


# --- event generation ----------------------------------------------------------------------


def _sync_result(p: Prepared, raw_text=None, source=None) -> dict:
    """Final result from the existing sync service; with raw_text it reuses the streamed provider text."""
    import handler

    if raw_text is None:
        return handler.DISPATCH[p.sync_action](p.body, p.ctx)
    if p.kind == "draft":
        import drafting_engine

        with drafting_engine.prestreamed_text(raw_text):
            return handler.DISPATCH[p.sync_action](p.body, p.ctx)
    import chat_service

    def provider(_request):
        parsed = chat_service.parse_provider_text(raw_text)
        return {**parsed, "provider": getattr(source, "provider", None), "model": getattr(source, "model", None)}

    return chat_service.send_chat_turn(p.body, p.ctx, provider=provider)


def _retryable(err) -> bool:
    return getattr(err, "code", "internal_error") not in _NOT_RETRYABLE


def _failure(p: Prepared, err, last_seq) -> dict:
    code = err.code if isinstance(err, MablopError) else "internal_error"
    return _event(
        p.kind, "interrupted", p.request_id, status="stream_interrupted", retryable=_retryable(err),
        reason=code, lastSeq=last_seq,
    )


def iter_events(p: Prepared):
    """Yield protocol events for one prepared request. Runs inside the acting user's scope."""
    with user_scope.bind(p.ctx.user_id):
        done = _read_record(p.kind, p.request_id)
        if done is not None and done.get("status") == "completed" and isinstance(done.get("result"), dict):
            yield _event(p.kind, "started", p.request_id, streaming=False, replayed=True)
            yield _event(p.kind, "completed", p.request_id, status="completed", replayed=True, result=done["result"])
            return
        _claim(p.kind, p.request_id)  # may raise conflict; caller maps it before any event is sent
        yield from _run_claimed(p)


def _run_claimed(p: Prepared):
    factory = _source_factories.get(p.kind)
    source = None
    try:
        if backend_streaming_enabled() and factory is not None:
            source = factory(p.kind, p.body, p.ctx)
    except Exception:  # noqa: BLE001 - an unusable stream source means sync completion
        source = None
    streaming = bool(source is not None and getattr(source, "supports_stream", False) is True)
    yield _event(p.kind, "started", p.request_id, streaming=streaming)

    raw_text, seq = None, 0
    if streaming:
        parts = []
        try:
            for delta in source.deltas():
                if not isinstance(delta, str) or delta == "":
                    continue
                seq += 1
                parts.append(delta)
                yield _event(p.kind, "delta", p.request_id, seq=seq, text=delta)
        except GeneratorExit:  # client went away before anything was saved: free the requestId
            _release(p.kind, p.request_id)
            raise
        except Exception:  # noqa: BLE001 - mid-stream cut: fall back to a saved result, else report it
            saved = _saved_result(p.kind, p.body, p.ctx, p.request_id)
            if saved is not None:
                yield _event(
                    p.kind, "completed", p.request_id, status="completed_with_fallback",
                    reason="stream_cut", result=saved,
                )
                return
            _release(p.kind, p.request_id)
            yield _event(
                p.kind, "interrupted", p.request_id, status="stream_interrupted", retryable=True,
                reason="stream_cut", lastSeq=seq,
            )
            return
        raw_text = "".join(parts)

    try:
        result = _sync_result(p, raw_text, source)
        _complete(p.kind, p.request_id, result)
    except Exception as err:  # noqa: BLE001 - nothing was saved: the client may retry the same requestId
        _release(p.kind, p.request_id)
        yield _failure(p, err, seq)
        return
    yield _event(p.kind, "completed", p.request_id, status="completed", result=result)


# --- entry point ---------------------------------------------------------------------------


def handle(event: dict):
    """Return (status, headers, events). `events` is None for a plain JSON error/preflight body."""
    event = event or {}
    headers = event.get("headers") or {}
    method = ((event.get("requestContext") or {}).get("http") or {}).get("method", "POST")
    try:
        cors = cors_headers(headers)
        if str(method).upper() == "OPTIONS":
            return 204, dict(cors), None
        mode, prepared = prepare(event, headers)
        if mode == "capabilities":
            return 200, {**prepared, "content-type": "application/json"}, [capabilities()]
        return 200, {**prepared.cors, "content-type": NDJSON, "cache-control": "no-store"}, _claimed_events(prepared)
    except MablopError as err:
        return _error(err, headers)
    except Exception:  # noqa: BLE001 - generic failure; detail never reaches the client
        return _error(MablopError("internal_error", "요청을 처리하지 못했습니다."), headers)


def _claimed_events(p: Prepared):
    """Claim eagerly so conflict becomes an HTTP 409 before the response starts, then stream."""
    with user_scope.bind(p.ctx.user_id):
        done = _read_record(p.kind, p.request_id)
        if done is None or done.get("status") != "completed":
            _claim(p.kind, p.request_id)
            claimed = True
        else:
            claimed = False
    return _EventStream(p, claimed)


class _EventStream:
    """Iterator over events; the claim already happened (or the replay needs none)."""

    def __init__(self, p, claimed):
        self._gen = _run_claimed_scoped(p) if claimed else iter_events(p)

    def __iter__(self):
        return self._gen

    def close(self):
        self._gen.close()


def _run_claimed_scoped(p):
    with user_scope.bind(p.ctx.user_id):
        yield from _run_claimed(p)


def _error(err, headers):
    try:
        cors = cors_headers(headers)
    except MablopError:
        cors = {}
    body = errors.error_body(err.code, err.message)
    if err.code == "conflict":
        body["error"]["retryable"] = True
    return err.status, {**cors, "content-type": "application/json"}, [body]
