"""gemini_http: header-only key, thought parts dropped, 503 retried once, errors carry status only."""
import io
import json
import urllib.error

import pytest

import gemini_http
import gemini_policy
from errors import MablopError

KEY = "AQ.Ab" + "x" * 40


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _ok(text="# 초안"):
    body = {"candidates": [{"content": {"parts": [{"text": "생각", "thought": True}, {"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 7}}
    return _Resp(json.dumps(body).encode("utf-8"))


def test_key_goes_in_header_not_url_and_thoughts_are_dropped(monkeypatch):
    seen = []
    monkeypatch.setattr(gemini_http.urllib.request, "urlopen", lambda req, timeout: seen.append(req) or _ok())
    out = gemini_http.generate("prompt", "gemini-flash-latest", KEY)
    assert out == {"text": "# 초안", "usage": {"inputTokens": 5, "outputTokens": 7}}
    assert KEY not in seen[0].full_url
    assert seen[0].get_header("X-goog-api-key") == KEY


def test_503_is_retried_once_then_status_only_error(monkeypatch):
    calls = []
    monkeypatch.setattr(gemini_http, "_RETRY_DELAY_SECONDS", 0)

    def boom(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 503, "overloaded " + KEY, {}, None)

    monkeypatch.setattr(gemini_http.urllib.request, "urlopen", boom)
    with pytest.raises(gemini_http.GeminiHttpError) as exc:
        gemini_http.generate("prompt", "gemini-flash-latest", KEY)
    assert len(calls) == 2 and exc.value.status == 503 and KEY not in str(exc.value)


def test_quota_error_is_not_retried(monkeypatch):
    calls = []

    def boom(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 429, "quota", {}, None)

    monkeypatch.setattr(gemini_http.urllib.request, "urlopen", boom)
    with pytest.raises(gemini_http.GeminiHttpError):
        gemini_http.generate("prompt", "gemini-flash-latest", KEY)
    assert len(calls) == 1


def test_unsafe_model_id_is_rejected_without_a_call(monkeypatch):
    monkeypatch.setattr(gemini_http.urllib.request, "urlopen", lambda *a, **k: pytest.fail("called"))
    with pytest.raises(gemini_http.GeminiHttpError):
        gemini_http.generate("p", "../models/x?key=1", KEY)


@pytest.mark.parametrize("key", ["AIza" + "a" * 35, "AQ.Fake" + "a" * 40])
def test_both_key_formats_are_accepted(key):
    assert gemini_policy.validate_key(key) == key


@pytest.mark.parametrize("key", ["AQ.", "AQ. space " + "a" * 20, "sk-" + "a" * 30])
def test_bad_keys_are_rejected(key):
    with pytest.raises(MablopError):
        gemini_policy.validate_key(key)