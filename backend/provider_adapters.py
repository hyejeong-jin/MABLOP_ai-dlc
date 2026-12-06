"""Provider adapters with a standard ProviderResult (ai-draft-development-chatbot 5.1).

Each adapter reads its API key only at the server-side secret boundary
(`gemini_key_store` for Gemini, a SecretStore for DeepSeek) and hands it only to
an injectable transport. The key is never placed in a ProviderResult, an error
message, a log line or the prompt. Tests inject fake transports/secret stores.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import bedrock
import gemini_key_store
from errors import MablopError

_DEEPSEEK_KEY_SSM_ENV = "MABLOP_DEEPSEEK_KEY_SSM_PATH"
_DEEPSEEK_SECRET_NAME = "deepseek/api-key"


@dataclass(frozen=True)
class ProviderResult:
    """Standard result. Holds the generated text and usage metadata, never a key or the prompt."""
    provider: str
    model: str
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_hit: bool = False
    price_status: str = "unregistered"  # becomes "estimated" once the ledger (5.3) prices it


def _extract_text(response) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        for key in ("text", "outputText", "completion", "generation"):
            if isinstance(response.get(key), str):
                return response[key]
        content = response.get("content")
        if isinstance(content, list):
            return "".join(b.get("text", "") for b in content if isinstance(b, dict))
        choices = response.get("choices")  # OpenAI-style (DeepSeek)
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            msg = choices[0].get("message")
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                return msg["content"]
    return ""


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _call(transport, prompt: str, model: str, api_key: str, max_tokens: int):
    if callable(transport):
        return transport(prompt=prompt, model=model, api_key=api_key, max_tokens=max_tokens)
    if hasattr(transport, "generate"):
        return transport.generate(prompt=prompt, model=model, api_key=api_key, max_tokens=max_tokens)
    raise MablopError("provider_unavailable", "provider is unavailable")


class _KeyedAdapter:
    name = ""

    def __init__(self, transport=None):
        self._transport = transport

    def _secret(self) -> str | None:  # pragma: no cover - overridden
        raise NotImplementedError

    def available(self) -> bool:
        """Usable only with an injected transport and an active key (never reads the key out)."""
        return self._transport is not None and bool(self._secret())

    def generate(self, prompt: str, model: str, max_tokens: int = 4096) -> ProviderResult:
        key = self._secret()
        if not key or self._transport is None:
            raise MablopError("provider_unavailable", f"{self.name} provider is unavailable")
        try:
            response = _call(self._transport, prompt, model, key, max_tokens)
        except MablopError:
            raise
        except Exception:  # noqa: BLE001 - never surface transport text, it may echo the key
            raise MablopError("provider_error", f"{self.name} provider call failed") from None
        text = _extract_text(response)
        if not text:
            raise MablopError("provider_schema_invalid", f"{self.name} provider returned no draft")
        usage = response.get("usage") if isinstance(response, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        return ProviderResult(
            self.name, model, text,
            input_tokens=int(usage.get("inputTokens") or usage.get("prompt_tokens") or _estimate_tokens(prompt)),
            output_tokens=int(usage.get("outputTokens") or usage.get("completion_tokens") or _estimate_tokens(text)),
            cache_hit=bool(isinstance(response, dict) and response.get("cacheHit")),
        )


class GeminiAdapter(_KeyedAdapter):
    """Gemini through the administrator key boundary (gemini_key_store)."""
    name = "gemini"

    def _secret(self):
        return gemini_key_store.get_active_secret()


class DeepSeekAdapter(_KeyedAdapter):
    """Optional DeepSeek adapter. Its key lives in a SecretStore of the same kind as Gemini's."""
    name = "deepseek"

    def __init__(self, transport=None, secret_store=None):
        super().__init__(transport)
        self._store = secret_store

    def _secret(self):
        store = self._store
        if store is None:
            path = os.environ.get(_DEEPSEEK_KEY_SSM_ENV, "")
            if not path:
                return None
            store = self._store = gemini_key_store.SsmSecretStore(path)
        value = store.get(_DEEPSEEK_SECRET_NAME)
        return value or None


class BedrockAdapter:
    """Existing Bedrock text-generation path behind the same result shape."""
    name = "bedrock"

    def available(self) -> bool:
        return True

    def generate(self, prompt: str, model: str, max_tokens: int = 4096) -> ProviderResult:
        text = bedrock.text_generate(prompt, model)
        return ProviderResult("bedrock", model, text, _estimate_tokens(prompt), _estimate_tokens(text))


# Injectable DeepSeek wiring (Gemini's transport stays in drafting_engine for compatibility).
_deepseek = DeepSeekAdapter()


def set_deepseek_transport(transport, secret_store=None) -> None:
    """Inject a fake (or production) DeepSeek transport and its secret store."""
    global _deepseek
    _deepseek = DeepSeekAdapter(transport, secret_store)


def deepseek_adapter() -> DeepSeekAdapter:
    return _deepseek
