"""Chat_Service: multi-turn Draft_Session actions (ai-draft-development-chatbot Req 6.2-6.6, 6.9).

Actions (all run inside the handler's user_scope, so only the acting user's prefix is reachable):
create-draft-session, get-draft-session, list-draft-sessions, send-chat-turn, resume-chat-turn,
delete-draft-session. Identity fields in the body (userId, role, grantId) are never read.

The model call goes through a provider seam: a callable ``provider(request) -> dict`` with
request keys ``message``, ``markdown``, ``history`` and result keys ``assistantMessage``,
``markdown`` (full revised body) and optional ``provider``, ``model``, ``cost``. The default
provider uses the existing Bedrock text generation; tests inject a fake with set_provider().
"""
import hashlib
import re

import draft_history
import draft_session_store as store
import role_markdown_loader
from contracts import iso_ms
from errors import MablopError

CHAT_ACTIONS = frozenset(
    {
        "create-draft-session",
        "get-draft-session",
        "list-draft-sessions",
        "send-chat-turn",
        "resume-chat-turn",
        "delete-draft-session",
    }
)
MAX_MESSAGE_CHARS = 4000
HISTORY_TURNS = 10
_MARKER = "---MARKDOWN---"
_CLIENT_TURN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

_provider = None


def set_provider(fn) -> None:
    """Inject the provider callable (tests); None restores the default."""
    global _provider
    _provider = fn


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _chat_prompt(request: dict) -> str:
    history = "\n".join(
        f"사용자: {t.get('userMessage', '')}\n마블로브: {t.get('assistantMessage', '')}" for t in request["history"]
    )
    return (
        f"{request.get('role') or '당신은 블로그 초안 편집자 마블로브입니다.'}\n\n"
        f"[현재 본문]\n{request['markdown']}\n\n[대화 이력]\n{history}\n\n[사용자 요청]\n{request['message']}\n\n"
        f"먼저 사용자에게 건네는 짧은 대화체 답변(2~4문장)을 쓰고, 다음 줄에 {_MARKER} 한 줄을 쓴 뒤 수정된 본문 전체를 Markdown으로 쓰세요."
    )


def default_provider(request: dict) -> dict:
    """Policy-routed text path; the model must answer 'message --- MARKDOWN --- full body'.

    Uses the same cost-first default, quota checks and fallback chain as generate-draft
    (drafting_engine._run_provider_chain). Calls are recorded in the ledger as feature ``chat``.
    The result carries provider/model/cost status and the stream/fallback flags only.
    """
    import drafting_engine
    import provider_policy
    import usage_meter

    prompt = _chat_prompt(request)
    tier = request.get("tier") or drafting_engine.TIER_QUALITY
    estimated = drafting_engine._estimate_tokens(prompt)

    def attempt(name):
        model = drafting_engine._provider_model(name, tier)
        reason = None if name == "own" else usage_meter.check_provider_quota(name, model, estimated_tokens=estimated)
        if reason:  # per-call token cap and quota are re-checked with the real prompt size
            raise MablopError("quota_exceeded", f"{name} chat quota is exhausted ({reason})",
                              retryable=provider_policy.BLOCK_REASONS.get(reason, False), reason=reason)
        with usage_meter.feature_scope("chat"):
            if name == "bedrock":
                raw = drafting_engine.bedrock.text_generate(prompt, model)
            elif name == "deepseek":
                raw = drafting_engine.deepseek_generate(prompt, model)
            elif name == "own":
                import user_provider_keys

                raw = user_provider_keys.generate(prompt)["text"]
            else:
                raw = drafting_engine.gemini_generate(prompt, model)
        cost = {"status": "user-paid"} if name == "own" else {"status": usage_meter.cost_status(model)}
        return {**parse_provider_text(raw), "provider": name, "model": model, "cost": cost}

    if request.get("chatProvider") == "own":  # the member's own key: no service-paid fallback
        if not drafting_engine.provider_available("own"):
            raise MablopError("provider_unavailable", "마이페이지에서 내 API key를 먼저 등록해 주세요.")
        result = attempt("own")
        result.update({"fallbackUsed": False, "streamSupport": False})
        return result
    first = provider_policy.select_default_provider(drafting_engine.provider_available)
    result, used, attempts = drafting_engine._run_provider_chain(
        first, attempt,
        bedrock_fallback=bool(request.get("bedrockFallback")),
        failure_fallback=bool(request.get("failureFallback")),
    )
    result["fallbackUsed"] = used != first
    result["streamSupport"] = drafting_engine.provider_stream_support(used)
    if used != first:
        result["providerFallback"] = {"from": first, "to": used, "reasons": [a.get("reason") for a in attempts]}
    return result


def parse_provider_text(raw) -> dict:
    """Split 'answer --- MARKDOWN --- body'; anything else is an unusable result."""
    if not isinstance(raw, str) or _MARKER not in raw:
        raise MablopError("provider_schema_invalid", "마블로브 응답 형식이 올바르지 않습니다.")
    message, _, body = raw.partition(_MARKER)
    return {"assistantMessage": message.strip(), "markdown": body.strip("\n")}


def _call_provider(request: dict, provider) -> dict:
    fn = provider or _provider or default_provider
    try:
        result = fn(request)
    except MablopError as err:
        if err.code in ("provider_error", "provider_schema_invalid", "quota_exceeded", "provider_unavailable"):
            raise
        raise MablopError("provider_error", "마블로브 응답을 생성하지 못했습니다. 저장된 본문은 그대로입니다.") from None
    except Exception:  # noqa: BLE001 - provider detail never reaches the client
        raise MablopError("provider_error", "마블로브 응답을 생성하지 못했습니다. 저장된 본문은 그대로입니다.") from None
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("markdown"), str)
        or not result["markdown"].strip()
        or not isinstance(result.get("assistantMessage"), str)
    ):
        raise MablopError("provider_schema_invalid", "마블로브 응답 형식이 올바르지 않습니다.")
    return result


def _body(body) -> dict:
    return body if isinstance(body, dict) else {}


def create_draft_session(body, ctx) -> dict:
    import drafting_engine

    body = _body(body)
    draft_id = body.get("draftId")
    if not draft_history.valid_draft_id(draft_id):
        raise MablopError("bad_request", "draftId is required")
    draft = drafting_engine.get_result({"id": draft_id})  # not_found for a missing or foreign draft
    role = role_markdown_loader.load_role_markdown()  # configuration_error: no session is created
    sources = (draft.get("provenance") or {}).get("sources") or []
    source_ids = [s["sourceId"] for s in sources if isinstance(s, dict) and isinstance(s.get("sourceId"), str)]
    import uuid

    session = store.create_session(
        "session-" + uuid.uuid4().hex, draft_id, draft["markdown"], source_ids, body.get("title"),
        role_markdown=role_markdown_loader.metadata(role),
    )
    return {"session": session, "turns": [], "markdown": draft["markdown"], "provenanceSourceIds": source_ids}


def get_draft_session(body, ctx) -> dict:
    session = store.get_session(_body(body).get("sessionId"))
    return _snapshot(session)


def _snapshot(session: dict) -> dict:
    return {
        "session": session,
        "turns": store.list_turns(session["sessionId"], int(session.get("latestTurnNo", 0))),
        "markdown": store.read_latest(session["sessionId"]),
        "provenanceSourceIds": session.get("provenanceSourceIds", []),
    }


def list_draft_sessions(body, ctx) -> dict:
    body = _body(body)
    return store.list_sessions(body.get("limit"), body.get("cursor"))


def delete_draft_session(body, ctx) -> dict:
    return store.archive_session(_body(body).get("sessionId"))


def _client_turn_id(body: dict) -> str:
    value = body.get("clientTurnId")
    if not isinstance(value, str) or _CLIENT_TURN_RE.fullmatch(value) is None:
        raise MablopError("validation_error", "clientTurnId is required")
    return value


def _replay(session: dict, turn: dict) -> dict:
    """Return a stored completed turn, repairing a commit that stopped before the session moved."""
    if int(turn["turnNo"]) > int(session.get("latestTurnNo", 0)):
        session = store.finalize_turn(session["sessionId"], turn)
    return {
        "session": session,
        "turn": turn,
        "markdown": store.read_latest(session["sessionId"]),
        "replayed": True,
        "provider": turn.get("provider"), "model": turn.get("model"), "cost": turn.get("cost"),
        "streamSupport": turn.get("streamSupport") is True, "fallbackUsed": turn.get("fallbackUsed") is True,
    }


def resume_chat_turn(body, ctx) -> dict:
    body = _body(body)
    session = store.get_session(body.get("sessionId"))
    turn = store.find_turn_by_client_id(session, _client_turn_id(body))
    if turn is None:
        raise MablopError("not_found", "완료된 턴이 없습니다. 같은 clientTurnId로 다시 보내세요.")
    return _replay(session, turn)


def send_chat_turn(body, ctx, provider=None) -> dict:
    body = _body(body)
    session = store.get_session(body.get("sessionId"))
    client_turn_id = _client_turn_id(body)
    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        raise MablopError("validation_error", "message is required")
    if len(message) > MAX_MESSAGE_CHARS:
        raise MablopError("validation_error", f"message must be at most {MAX_MESSAGE_CHARS} characters")

    done = store.find_turn_by_client_id(session, client_turn_id)
    if done is not None:  # idempotent retry: no second provider call
        return _replay(session, done)

    latest_no = int(session.get("latestTurnNo", 0))
    expected = body.get("expectedTurnNo")
    if expected is not None and (isinstance(expected, bool) or expected != latest_no):
        raise MablopError("conflict", "Turn sequence changed; reload the session")

    current = store.read_latest(session["sessionId"])
    history = store.list_turns(session["sessionId"], latest_no)[-HISTORY_TURNS:]
    role = role_markdown_loader.load_role_markdown()  # configuration_error: body stays unchanged
    import drafting_engine
    import gemini_policy

    # Authorization comes from the verified ctx, never from identity fields in the body.
    tier = getattr(ctx, "tier", None) or drafting_engine.TIER_QUALITY
    bedrock_fallback = getattr(ctx, "role", None) == "admin" or tier == drafting_engine.TIER_QUALITY
    result = _call_provider(
        {
            "message": message, "markdown": current, "history": history, "role": role["text"],
            "tier": tier, "bedrockFallback": bedrock_fallback,
            "failureFallback": gemini_policy.fallback_allowed(body.get("allowProviderFallback")),
            "chatProvider": "own" if body.get("chatProvider") == "own" else None,
        },
        provider,
    )

    now = iso_ms()
    turn_no = latest_no + 1
    cost = result.get("cost") if isinstance(result.get("cost"), dict) else {"status": "unregistered"}
    turn = {
        "v": 1,
        "sessionId": session["sessionId"],
        "turnNo": turn_no,
        "clientTurnId": client_turn_id,
        "userMessage": message,
        "assistantMessage": result["assistantMessage"],
        "inputMarkdownHash": _sha(current),
        "outputMarkdownKey": store.turn_output_key(session["sessionId"], turn_no, client_turn_id),
        "status": "completed",
        "createdAt": now,
        "completedAt": now,
        "provider": result.get("provider"),
        "model": result.get("model"),
        "cost": cost,
        "streamSupport": result.get("streamSupport") is True,
        "fallbackUsed": result.get("fallbackUsed") is True,
        "roleMarkdownVersion": role["version"],
        "roleMarkdownChecksum": role["checksum"],
        "provenanceSourceIds": session.get("provenanceSourceIds", []),
    }
    fb = result.get("providerFallback")
    if turn["fallbackUsed"] and isinstance(fb, dict):
        turn["providerFallback"] = {k: fb.get(k) for k in ("from", "to", "reasons")}
    saved = store.commit_turn(session, turn, result["markdown"])
    fresh = store.get_session(session["sessionId"])
    return {
        "session": fresh, "turn": saved, "markdown": store.read_latest(session["sessionId"]), "replayed": False,
        "provider": saved.get("provider"), "model": saved.get("model"), "cost": saved.get("cost"),
        "streamSupport": saved.get("streamSupport") is True, "fallbackUsed": saved.get("fallbackUsed") is True,
    }


# Handler dispatch entries (body, ctx) -> result.
ACTIONS = {
    "create-draft-session": lambda body, ctx: create_draft_session(body, ctx),
    "get-draft-session": lambda body, ctx: get_draft_session(body, ctx),
    "list-draft-sessions": lambda body, ctx: list_draft_sessions(body, ctx),
    "send-chat-turn": lambda body, ctx: send_chat_turn(body, ctx),
    "resume-chat-turn": lambda body, ctx: resume_chat_turn(body, ctx),
    "delete-draft-session": lambda body, ctx: delete_draft_session(body, ctx),
}
