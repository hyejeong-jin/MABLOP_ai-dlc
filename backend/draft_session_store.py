"""Draft_Session storage under users/{userId}/chat/ (ai-draft-development-chatbot design: Data Models).

Keys (all built through s3store.chat_key, so only the acting user's prefix is reachable):
  chat/sessions/{sessionId}.json                      session metadata
  chat/sessions/{sessionId}/latest.md                 latest body
  chat/sessions/{sessionId}/turns/{n}.json            completed turn record
  chat/sessions/{sessionId}/turns/{n}.{tag}.md        output body of turn n (tag = hash of clientTurnId)

A turn becomes visible only when its record exists; the session's latestTurnNo/latest.md move
after it. A retry with the same clientTurnId repairs a half-finished commit (finalize_turn).
"""
import hashlib
import re

import s3store
from contracts import iso_ms
from errors import MablopError

SESSION_PREFIX = "sessions/"
LIST_CAP = 100
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
NOT_FOUND = "Draft session not found"


def valid_id(value) -> bool:
    """Safe path segment: 1-64 chars of letters, digits, '-' or '_'."""
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def require_session_id(value) -> str:
    if not valid_id(value):
        raise MablopError("not_found", NOT_FOUND)  # same answer as a missing/foreign session
    return value


def session_key(session_id: str) -> str:
    return s3store.chat_key(f"{SESSION_PREFIX}{session_id}.json")


def latest_key(session_id: str) -> str:
    return s3store.chat_key(f"{SESSION_PREFIX}{session_id}/latest.md")


def turn_key(session_id: str, turn_no: int) -> str:
    return s3store.chat_key(f"{SESSION_PREFIX}{session_id}/turns/{int(turn_no)}.json")


def turn_output_key(session_id: str, turn_no: int, client_turn_id: str) -> str:
    tag = hashlib.sha256(client_turn_id.encode("utf-8")).hexdigest()[:12]
    return s3store.chat_key(f"{SESSION_PREFIX}{session_id}/turns/{int(turn_no)}.{tag}.md")


def _read_text(key: str):
    got = s3store.head(key)
    if got is None:
        return None
    return s3store.get_bytes(key).decode("utf-8")


def create_session(session_id: str, draft_id: str, markdown: str, source_ids=None, title=None,
                   role_markdown=None) -> dict:
    """Write latest.md, then the session record (If-None-Match); returns the session dict."""
    now = iso_ms()
    session = {
        "v": 1,
        "sessionId": session_id,
        "ownerId": _owner_id(),
        "draftId": draft_id,
        "title": title if isinstance(title, str) and title.strip() else None,
        "status": "active",
        "createdAt": now,
        "updatedAt": now,
        "roleMarkdown": role_markdown,
        "latestMarkdownKey": latest_key(session_id),
        "latestTurnNo": 0,
        "providerPolicyVersion": None,
        "provenanceSourceIds": list(source_ids or []),
        "archivedAt": None,
    }
    s3store.put_bytes(latest_key(session_id), markdown.encode("utf-8"), content_type="text/markdown")
    if not s3store.put_json_if_absent(session_key(session_id), session):
        raise MablopError("conflict", "Draft session already exists")
    return session


def _owner_id() -> str:
    import user_scope

    return user_scope.current_user_id()


def get_session(session_id: str) -> dict:
    """The acting user's active session; missing, archived or foreign all read as not_found."""
    require_session_id(session_id)
    found = s3store.read_json_optional(session_key(session_id))
    if found is None:
        raise MablopError("not_found", NOT_FOUND)
    session = found[0]
    if not isinstance(session, dict) or session.get("ownerId") != _owner_id() or session.get("status") != "active":
        raise MablopError("not_found", NOT_FOUND)
    return session


def read_latest(session_id: str) -> str:
    text = _read_text(latest_key(session_id))
    if text is None:
        raise MablopError("not_found", NOT_FOUND)
    return text


def read_turn(session_id: str, turn_no: int):
    found = s3store.read_json_optional(turn_key(session_id, turn_no))
    return found[0] if found is not None else None


def list_turns(session_id: str, latest_turn_no: int) -> list:
    turns = []
    for n in range(1, latest_turn_no + 1):
        turn = read_turn(session_id, n)
        if turn is not None:
            turns.append(turn)
    return turns


def find_turn_by_client_id(session: dict, client_turn_id: str):
    """Completed turn with this clientTurnId. Also looks at latestTurnNo+1 (a commit awaiting repair)."""
    sid = session["sessionId"]
    for n in range(1, int(session.get("latestTurnNo", 0)) + 2):
        turn = read_turn(sid, n)
        if turn is not None and turn.get("clientTurnId") == client_turn_id:
            return turn
    return None


def finalize_turn(session_id: str, turn: dict) -> dict:
    """Make a stored turn current: copy its output to latest.md, then advance the session.

    Safe to repeat. Raises conflict when the turn does not directly follow the session's latest turn.
    """
    turn_no = int(turn["turnNo"])
    output = _read_text(turn["outputMarkdownKey"])
    if output is None:
        raise MablopError("internal_error")
    session_now = s3store.read_json_optional(session_key(session_id))
    if session_now is None:
        raise MablopError("not_found", NOT_FOUND)
    if int(session_now[0].get("latestTurnNo", 0)) < turn_no:
        s3store.put_bytes(latest_key(session_id), output.encode("utf-8"), content_type="text/markdown")

    def mutate(current):
        have = int(current.get("latestTurnNo", 0))
        if have >= turn_no:
            return current
        if have != turn_no - 1:
            raise MablopError("conflict", "Turn sequence changed; reload the session")
        updated = dict(current)
        updated["latestTurnNo"] = turn_no
        updated["updatedAt"] = iso_ms()
        sources = turn.get("provenanceSourceIds")
        if isinstance(sources, list):
            updated["provenanceSourceIds"] = sources
        return updated

    return s3store.update_json(session_key(session_id), mutate)


def commit_turn(session: dict, turn: dict, output_markdown: str) -> dict:
    """Persist one completed turn and advance the session; returns the stored turn record."""
    sid = session["sessionId"]
    turn_no = int(turn["turnNo"])
    if turn_no != int(session.get("latestTurnNo", 0)) + 1:
        raise MablopError("conflict", "Turn sequence changed; reload the session")
    s3store.put_bytes(turn["outputMarkdownKey"], output_markdown.encode("utf-8"), content_type="text/markdown")
    if not s3store.put_json_if_absent(turn_key(sid, turn_no), turn):
        existing = read_turn(sid, turn_no)
        if existing is None or existing.get("clientTurnId") != turn.get("clientTurnId"):
            raise MablopError("conflict", "Another turn was saved first; reload the session")
        turn = existing
    finalize_turn(sid, turn)
    return turn


def list_sessions(limit=None, cursor=None) -> dict:
    """The acting user's active sessions, newest first, as summaries (no bodies)."""
    try:
        size = max(1, min(int(limit), LIST_CAP)) if limit is not None else 50
    except (TypeError, ValueError):
        raise MablopError("validation_error", "limit must be an integer") from None
    try:
        offset = int(cursor) if cursor not in (None, "") else 0
        if offset < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise MablopError("validation_error", "invalid cursor") from None
    prefix = s3store.chat_key(SESSION_PREFIX)
    sessions = []
    for obj in s3store.list_keys(prefix):
        name = obj["key"][len(prefix):]
        if "/" in name or not name.endswith(".json"):
            continue
        found = s3store.read_json_optional(obj["key"])
        s = found[0] if found else None
        if isinstance(s, dict) and s.get("status") == "active" and s.get("ownerId") == _owner_id():
            sessions.append(summary(s))
    sessions.sort(key=lambda s: (s["updatedAt"], s["sessionId"]), reverse=True)
    page = sessions[offset:offset + size]
    more = offset + size < len(sessions)
    return {"sessions": page, "nextCursor": str(offset + size) if more else None}


def summary(session: dict) -> dict:
    return {k: session.get(k) for k in
            ("sessionId", "draftId", "title", "status", "createdAt", "updatedAt", "latestTurnNo")}


def archive_session(session_id: str) -> dict:
    """Soft delete: status archived; data stays in the user's prefix."""
    get_session(session_id)

    def mutate(current):
        updated = dict(current)
        updated["status"] = "archived"
        updated["archivedAt"] = iso_ms()
        updated["updatedAt"] = updated["archivedAt"]
        return updated

    s3store.update_json(session_key(session_id), mutate)
    return {"sessionId": session_id, "archived": True}
