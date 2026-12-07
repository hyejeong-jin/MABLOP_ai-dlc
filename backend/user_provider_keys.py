"""Members' own AI API keys ("내 API key", bring-your-own-key).

A member registers a key for Anthropic (Claude), OpenAI or Google (Gemini) and picks a model.
Drafts (draftProvider "own") and chat turns (chatProvider "own") then call that provider with the
member's key, so the member's own provider account pays for the call.

Storage:
- The key is one SSM SecureString per member and provider at
  ``{MABLOP_USER_KEY_SSM_PREFIX}/{userId}/{provider}`` (default prefix ``/mablop/user-keys``).
  The userId always comes from the verified Session_Token (user_scope), never from the body.
- Non-secret metadata (provider, model, key hint, fingerprint, timestamps) lives in the member's
  own S3 prefix at ``metadata/provider-keys.json``.

The key is never returned, logged, put into an error message, prompt, provenance or ledger.
Provider HTTP calls go only to fixed https hosts; errors carry a status-based message only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

import auth_log
import s3store
import user_scope
from errors import MablopError

PROVIDERS = ("anthropic", "openai", "google")
PROVIDER_LABEL = {"anthropic": "Claude (Anthropic)", "openai": "ChatGPT (OpenAI)", "google": "Gemini (Google)"}
_KEY_RE = {
    "anthropic": re.compile(r"^sk-ant-[A-Za-z0-9_\-]{20,200}$"),
    "openai": re.compile(r"^sk-[A-Za-z0-9_\-]{20,200}$"),
    "google": re.compile(r"^(?:AIza[A-Za-z0-9_\-]{16,100}|AQ\.[A-Za-z0-9_\-]{16,200})$"),
}
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{1,99}$")
_USER_ID_RE = re.compile(r"^u_[0-9a-f]{16}$")
_META_KEY = "metadata/provider-keys.json"
_PREFIX_ENV = "MABLOP_USER_KEY_SSM_PREFIX"
_DEFAULT_PREFIX = "/mablop/user-keys"
_TIMEOUT_SECONDS = 300  # large models (e.g. Opus) can take minutes for a full draft
_LIST_TIMEOUT_SECONDS = 20

ACTIONS_NAMES = frozenset({"user-key-status", "user-key-register", "user-key-delete",
                           "user-key-select", "user-key-models"})

_TOMBSTONE = "deleted"  # removing a key overwrites it; the role has no ssm:DeleteParameter
_ssm_client = None
_transport = None  # tests inject a fake: fn(method, url, headers, body, timeout) -> (status, dict)


# --- injection points --------------------------------------------------------------------------

def set_transport(fn) -> None:
    global _transport
    _transport = fn


def set_ssm_client(client) -> None:
    global _ssm_client
    _ssm_client = client


def _ssm():
    global _ssm_client
    if _ssm_client is None:
        import boto3

        _ssm_client = boto3.client("ssm", region_name=os.environ.get("MABLOP_BEDROCK_REGION", "us-east-1"))
    return _ssm_client


# --- helpers -----------------------------------------------------------------------------------

def _now() -> str:
    v = datetime.now(timezone.utc)
    return v.strftime("%Y-%m-%dT%H:%M:%S.") + f"{v.microsecond // 1000:03d}Z"


def _user_id() -> str:
    uid = user_scope.current_user_id()
    if not _USER_ID_RE.fullmatch(uid or ""):
        raise MablopError("internal_error")
    return uid


def _param_name(user_id: str, provider: str) -> str:
    prefix = (os.environ.get(_PREFIX_ENV) or _DEFAULT_PREFIX).rstrip("/")
    return f"{prefix}/{user_id}/{provider}"


def _provider(value) -> str:
    if value not in PROVIDERS:
        raise MablopError("validation_error", "provider는 anthropic, openai, google 중 하나여야 해요.")
    return value


def _model(value) -> str:
    if not isinstance(value, str) or not _MODEL_RE.fullmatch(value.strip()):
        raise MablopError("validation_error", "모델 이름이 올바르지 않아요.")
    return value.strip()


def _hint(key: str) -> str:
    return f"{key[:6]}…{key[-4:]}"


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def _load_meta() -> dict:
    found = s3store.read_json_optional(s3store.user_key(_META_KEY))
    meta = found[0] if found and isinstance(found[0], dict) else {}
    meta.setdefault("v", 1)
    meta.setdefault("providers", {})
    meta.setdefault("active", None)
    return meta


def _save_meta(meta: dict) -> None:
    s3store.put_json(s3store.user_key(_META_KEY), meta)


def _public(meta: dict) -> dict:
    rows = []
    for name in PROVIDERS:
        item = meta["providers"].get(name)
        if not item:
            continue
        rows.append({k: item.get(k) for k in ("provider", "model", "keyHint", "keyFingerprint",
                                                "createdAt", "updatedAt", "lastUsedAt")}
                    | {"label": PROVIDER_LABEL[name], "active": meta.get("active") == name})
    active = meta.get("active")
    return {"providers": rows, "active": active if active in meta["providers"] else None}


def _read_secret(user_id: str, provider: str) -> str | None:
    client = _ssm()
    try:
        value = client.get_parameter(Name=_param_name(user_id, provider), WithDecryption=True)["Parameter"]["Value"]
    except client.exceptions.ParameterNotFound:
        return None
    return None if not value or value == _TOMBSTONE else value


def _erase(user_id: str, provider: str) -> None:
    _ssm().put_parameter(Name=_param_name(user_id, provider), Value=_TOMBSTONE, Type="SecureString",
                         Overwrite=True, Tier="Standard")


def _http(method: str, url: str, headers: dict, body: dict | None, timeout: int):
    """(status, json) for one HTTPS call; never raises with response text."""
    if _transport is not None:
        return _transport(method, url, headers, body, timeout)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https hosts
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as err:
        return err.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError):
        return 0, {}


_STATUS_MESSAGE = {
    0: "AI 서비스에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.",
    400: "AI 서비스가 요청을 거절했어요. 모델 이름이나 글 길이를 확인해 주세요.",
    401: "API key가 거부되었어요. 마이페이지에서 key를 다시 등록해 주세요.",
    403: "API key에 이 모델을 쓸 권한이 없어요. 결제·권한 설정을 확인해 주세요.",
    404: "선택한 모델을 찾을 수 없어요. 마이페이지에서 모델을 다시 골라 주세요.",
    429: "내 API 계정의 사용 한도나 크레딧이 부족해요. 잠시 후 다시 시도하거나 결제 상태를 확인해 주세요.",
}


def _raise_for(status: int) -> None:
    message = _STATUS_MESSAGE.get(status) or (
        "AI 서비스가 잠시 응답하지 않아요. 잠시 후 다시 시도해 주세요." if status >= 500 else _STATUS_MESSAGE[400]
    )
    raise MablopError("provider_error", message, retryable=status in (0, 429) or status >= 500)


# --- provider calls ----------------------------------------------------------------------------

def _list_models(provider: str, key: str) -> list[str]:
    if provider == "anthropic":
        status, data = _http("GET", "https://api.anthropic.com/v1/models?limit=100",
                             {"x-api-key": key, "anthropic-version": "2023-06-01"}, None, _LIST_TIMEOUT_SECONDS)
        ids = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
    elif provider == "openai":
        status, data = _http("GET", "https://api.openai.com/v1/models",
                             {"Authorization": f"Bearer {key}"}, None, _LIST_TIMEOUT_SECONDS)
        ids = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
        ids = [i for i in ids if isinstance(i, str) and re.match(r"^(gpt-|o\d|chatgpt-)", i)
               and not re.search(r"(audio|realtime|transcribe|tts|image|search|embedding)", i)]
    else:
        status, data = _http("GET", "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                             {"x-goog-api-key": key}, None, _LIST_TIMEOUT_SECONDS)
        ids = [str(m.get("name", "")).removeprefix("models/") for m in data.get("models", [])
               if isinstance(m, dict) and "generateContent" in (m.get("supportedGenerationMethods") or [])
               and not re.search(r"(tts|image|embedding|aqa)", str(m.get("name", "")))]
    if status != 200:
        _raise_for(status)
    return sorted({i for i in ids if isinstance(i, str) and _MODEL_RE.fullmatch(i)}, reverse=True)


def _generate(provider: str, key: str, model: str, prompt: str, max_tokens: int) -> dict:
    if provider == "anthropic":
        status, data = _http("POST", "https://api.anthropic.com/v1/messages",
                             {"x-api-key": key, "anthropic-version": "2023-06-01"},
                             {"model": model, "max_tokens": max_tokens,
                              "messages": [{"role": "user", "content": prompt}]}, _TIMEOUT_SECONDS)
        text = "".join(b.get("text", "") for b in data.get("content", []) if isinstance(b, dict) and b.get("type") == "text")
        usage = data.get("usage") or {}
        tokens = (usage.get("input_tokens"), usage.get("output_tokens"))
    elif provider == "openai":
        status, data = _http("POST", "https://api.openai.com/v1/chat/completions",
                             {"Authorization": f"Bearer {key}"},
                             {"model": model, "max_completion_tokens": max_tokens,
                              "messages": [{"role": "user", "content": prompt}]}, _TIMEOUT_SECONDS)
        choices = data.get("choices") or [{}]
        text = ((choices[0] or {}).get("message") or {}).get("content") or ""
        usage = data.get("usage") or {}
        tokens = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
    else:
        if not re.fullmatch(r"^[a-z0-9][a-z0-9.\-]{1,63}$", model):
            raise MablopError("validation_error", "모델 이름이 올바르지 않아요.")
        status, data = _http("POST", f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                             {"x-goog-api-key": key},
                             {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                              "generationConfig": {"maxOutputTokens": max(max_tokens, 8192)}}, _TIMEOUT_SECONDS)
        cands = data.get("candidates") or [{}]
        parts = ((cands[0] or {}).get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        meta = data.get("usageMetadata") or {}
        tokens = (meta.get("promptTokenCount"), meta.get("candidatesTokenCount"))
    if status != 200:
        _raise_for(status)
    if not text.strip():
        raise MablopError("provider_schema_invalid", "AI 서비스가 빈 응답을 보냈어요. 다시 시도해 주세요.", retryable=True)
    return {"text": text, "inputTokens": int(tokens[0] or 0), "outputTokens": int(tokens[1] or 0)}


# --- public API used by drafting and chat ------------------------------------------------------

def active() -> dict | None:
    """{"provider", "model"} of the acting member's selected own key, or None (no secret)."""
    try:
        meta = _load_meta()
    except Exception:  # noqa: BLE001 - unreadable metadata means "not configured"
        return None
    name = meta.get("active")
    item = meta["providers"].get(name) if name else None
    if not item or not item.get("model"):
        return None
    return {"provider": name, "model": item["model"], "label": PROVIDER_LABEL[name]}


def generate(prompt: str, max_tokens: int = 8192) -> dict:
    """Call the member's selected provider with their own key. Returns text, provider, model, tokens."""
    selected = active()
    if selected is None:
        raise MablopError("provider_unavailable", "마이페이지에서 내 API key를 먼저 등록해 주세요.")
    user_id = _user_id()
    key = _read_secret(user_id, selected["provider"])
    if not key:
        raise MablopError("provider_unavailable", "등록된 API key를 찾을 수 없어요. 마이페이지에서 다시 등록해 주세요.")
    out = _generate(selected["provider"], key, selected["model"], prompt, max_tokens)
    try:  # best-effort "last used"; never fails the call
        meta = _load_meta()
        if selected["provider"] in meta["providers"]:
            meta["providers"][selected["provider"]]["lastUsedAt"] = _now()
            _save_meta(meta)
    except Exception:  # noqa: BLE001
        pass
    return {**out, "provider": selected["provider"], "model": selected["model"]}


def purge_user(user_id: str) -> None:
    """Delete every stored key of a user (account deletion). Best-effort, idempotent."""
    if not _USER_ID_RE.fullmatch(user_id or ""):
        return
    for name in PROVIDERS:
        try:
            if _read_secret(user_id, name):
                _erase(user_id, name)
        except Exception:  # noqa: BLE001 - missing parameter or transient error
            pass


# --- actions -----------------------------------------------------------------------------------

def _body(body) -> dict:
    return body if isinstance(body, dict) else {}


def status(body, ctx) -> dict:
    return _public(_load_meta())


def register(body, ctx) -> dict:
    """Validate the key with the provider (list models), store it, and select it."""
    body = _body(body)
    provider = _provider(body.get("provider"))
    key = body.get("apiKey")
    if not isinstance(key, str) or not _KEY_RE[provider].fullmatch(key.strip()):
        raise MablopError("validation_error", "API key 형식이 올바르지 않아요. 복사한 key 전체를 붙여넣어 주세요.")
    key = key.strip()
    models = _list_models(provider, key)  # proves the key works before anything is stored
    model = body.get("model")
    model = _model(model) if model else (models[0] if models else None)
    if model is None:
        raise MablopError("validation_error", "사용할 모델을 골라 주세요.")
    user_id = _user_id()
    _ssm().put_parameter(Name=_param_name(user_id, provider), Value=key, Type="SecureString",
                         Overwrite=True, Tier="Standard")
    meta = _load_meta()
    now = _now()
    previous = meta["providers"].get(provider) or {}
    meta["providers"][provider] = {
        "provider": provider, "model": model, "keyHint": _hint(key), "keyFingerprint": _fingerprint(key),
        "createdAt": previous.get("createdAt") or now, "updatedAt": now, "lastUsedAt": previous.get("lastUsedAt"),
    }
    meta["active"] = provider
    _save_meta(meta)
    auth_log.log("user-key-register", "ok", user_id)
    return {**_public(meta), "models": models}


def models(body, ctx) -> dict:
    """Model ids the member's stored key can use (for the model picker)."""
    provider = _provider(_body(body).get("provider"))
    key = _read_secret(_user_id(), provider)
    if not key:
        raise MablopError("not_found", "등록된 API key가 없어요.")
    return {"provider": provider, "models": _list_models(provider, key)}


def select(body, ctx) -> dict:
    """Pick which registered provider (and model) "내 API key" uses."""
    body = _body(body)
    provider = _provider(body.get("provider"))
    meta = _load_meta()
    if provider not in meta["providers"]:
        raise MablopError("not_found", "먼저 이 서비스의 API key를 등록해 주세요.")
    if body.get("model"):
        meta["providers"][provider]["model"] = _model(body.get("model"))
        meta["providers"][provider]["updatedAt"] = _now()
    meta["active"] = provider
    _save_meta(meta)
    return _public(meta)


def delete(body, ctx) -> dict:
    provider = _provider(_body(body).get("provider"))
    user_id = _user_id()
    if _read_secret(user_id, provider):
        _erase(user_id, provider)
    meta = _load_meta()
    meta["providers"].pop(provider, None)
    if meta.get("active") == provider:
        meta["active"] = next(iter(meta["providers"]), None)
    _save_meta(meta)
    auth_log.log("user-key-delete", "ok", user_id)
    return _public(meta)


ACTIONS = {
    "user-key-status": status,
    "user-key-register": register,
    "user-key-delete": delete,
    "user-key-select": select,
    "user-key-models": models,
}