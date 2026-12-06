"""Production Gemini transport: one generateContent call over HTTPS (stdlib only).

The key travels only in the ``x-goog-api-key`` header (never in the URL, so it
cannot reach access logs). Errors carry only the HTTP status, never the body,
which may echo the prompt.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,63}$")
_TIMEOUT_SECONDS = 120
_RETRY_DELAY_SECONDS = 2


class GeminiHttpError(RuntimeError):
    """Transport failure with the HTTP status only."""

    def __init__(self, status: int):
        super().__init__(f"gemini http {status}")
        self.status = status


def generate(prompt: str, model: str, api_key: str, max_tokens: int = 4096) -> dict:
    """Return {"text", "usage"} for one prompt; raises GeminiHttpError on any HTTP failure."""
    if not _MODEL_RE.fullmatch(model or ""):
        raise GeminiHttpError(400)
    body = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        # Thinking models spend output tokens on reasoning, so leave room for the draft.
        "generationConfig": {"maxOutputTokens": max(int(max_tokens), 8192)},
    }).encode("utf-8")
    request = urllib.request.Request(
        _ENDPOINT.format(model=model),
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
    )
    payload = None
    for attempt in range(2):  # one retry only for 503 (model overloaded), never for quota/auth
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https host
                payload = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as err:
            if err.code == 503 and attempt == 0:
                time.sleep(_RETRY_DELAY_SECONDS)
                continue
            raise GeminiHttpError(err.code) from None
        except (urllib.error.URLError, TimeoutError, ValueError):
            raise GeminiHttpError(0) from None
    candidates = payload.get("candidates") or []
    parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
    meta = payload.get("usageMetadata") or {}
    return {
        "text": text,
        "usage": {
            "inputTokens": int(meta.get("promptTokenCount") or 0),
            "outputTokens": int(meta.get("candidatesTokenCount") or 0),
        },
    }