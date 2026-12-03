"""Administrator Gemini key metadata and secret-storage boundary.

The metadata document is safe to persist at ``users/_auth``.  The key itself is
passed only to the injected ``SecretStore`` implementation.  Production wiring
can provide an encrypted S3/KMS-backed implementation; tests provide
``InMemorySecretStore`` and never use an operating key.
"""
from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timezone
from typing import Protocol

import auth_log
import gemini_policy
from errors import MablopError

_METADATA_KEY = "gemini-key-metadata.json"
_SECRET_NAME = "gemini/admin/api-key"
_lock = threading.RLock()


class SecretStore(Protocol):
    """Opaque secret store contract. Implementations must encrypt at rest."""

    def put(self, name: str, secret: str) -> None: ...
    def get(self, name: str) -> str | None: ...
    def delete(self, name: str) -> None: ...


class InMemorySecretStore:
    """Small injectable fake used by unit tests and local development."""

    def __init__(self):
        self._values: dict[str, str] = {}

    def put(self, name: str, secret: str) -> None:
        self._values[name] = secret

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def delete(self, name: str) -> None:
        self._values.pop(name, None)


class EncryptedS3SecretStore:
    """Interface marker for production encrypted-S3 wiring.

    It intentionally cannot silently store plaintext. Applications must inject a
    concrete implementation that encrypts before ``s3store.put_bytes`` and
    decrypts only inside the provider boundary.
    """

    def put(self, name: str, secret: str) -> None:  # pragma: no cover - wiring guard
        raise NotImplementedError("inject an encrypted secret-store implementation")

    def get(self, name: str) -> str | None:  # pragma: no cover - wiring guard
        raise NotImplementedError("inject an encrypted secret-store implementation")

    def delete(self, name: str) -> None:  # pragma: no cover - wiring guard
        raise NotImplementedError("inject an encrypted secret-store implementation")


_secret_store: SecretStore = InMemorySecretStore()
_metadata: dict | None = None


def _metadata_key() -> str:
    """Global administrator metadata prefix, never a user-owned data prefix."""
    import s3store
    return s3store.auth_key(_METADATA_KEY)


def _load_metadata() -> dict | None:
    global _metadata
    if _metadata is not None:
        return _metadata
    try:
        import s3store
        found = s3store.read_json_optional(_metadata_key())
        _metadata = found[0] if found else None
    except Exception:
        # Unit tests can use the injected fake without configuring S3.
        _metadata = None
    return _metadata


def _save_metadata(value: dict) -> None:
    global _metadata
    _metadata = value
    try:
        import s3store
        s3store.put_json(_metadata_key(), value)
    except Exception:
        # The secret boundary remains usable with a fake/local store.
        pass


def set_secret_store(store: SecretStore) -> None:
    """Inject a fake or encrypted production store; never expose the stored value."""
    global _secret_store
    if not all(callable(getattr(store, name, None)) for name in ("put", "get", "delete")):
        raise TypeError("secret store must implement put/get/delete")
    _secret_store = store


def reset_for_tests() -> None:
    """Reset module state; intended for isolated tests only."""
    global _secret_store, _metadata
    _secret_store = InMemorySecretStore()
    _metadata = None


def _now() -> str:
    value = datetime.now(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]


def _public(metadata: dict | None) -> dict:
    """Return an allowlisted metadata shape, never a copy of arbitrary storage."""
    if not metadata:
        return {
            "configured": False,
            "status": "disabled",
            "createdAt": None,
            "rotatedAt": None,
            "lastUsedAt": None,
            "keyFingerprint": None,
        }
    return {field: metadata.get(field) for field in (
        "configured", "status", "createdAt", "rotatedAt", "lastUsedAt", "keyFingerprint"
    )}


def _audit(event: str, outcome: str, actor_id: str) -> None:
    # auth_log's allowlist contains only event/outcome/userId. No payload is passed.
    auth_log.log(event, outcome, actor_id)


def status() -> dict:
    with _lock:
        return _public(_load_metadata())


def register(secret: str, actor_id: str) -> dict:
    gemini_policy.validate_key(secret)
    with _lock:
        global _metadata
        current = _load_metadata()
        if current and current.get("configured"):
            raise MablopError("validation_error", "Gemini API key가 이미 등록되어 있습니다.")
        created = _now()
        _secret_store.put(_SECRET_NAME, secret)
        _save_metadata({
            "configured": True, "status": "active", "createdAt": created,
            "rotatedAt": None, "lastUsedAt": None, "keyFingerprint": _fingerprint(secret),
        })
        result = _public(_metadata)
    _audit("gemini-key-register", "ok", actor_id)
    return result


def rotate(secret: str, actor_id: str) -> dict:
    gemini_policy.validate_key(secret)
    with _lock:
        global _metadata
        current = _load_metadata()
        if not current or not current.get("configured"):
            raise MablopError("not_found", "Gemini API key가 설정되지 않았습니다.")
        rotated = _now()
        _secret_store.put(_SECRET_NAME, secret)
        _save_metadata({**current, "status": "active", "rotatedAt": rotated,
                        "keyFingerprint": _fingerprint(secret)})
        result = _public(_metadata)
    _audit("gemini-key-rotate", "ok", actor_id)
    return result


def disable(actor_id: str) -> dict:
    with _lock:
        global _metadata
        current = _load_metadata()
        if not current or not current.get("configured"):
            raise MablopError("not_found", "Gemini API key가 설정되지 않았습니다.")
        _secret_store.delete(_SECRET_NAME)
        _save_metadata({**current, "status": "disabled"})
        result = _public(_metadata)
    _audit("gemini-key-disable", "ok", actor_id)
    return result


def get_active_secret() -> str | None:
    """Provider-only access; callers must not serialize, log, or persist the result."""
    with _lock:
        current = _load_metadata()
        if not current or current.get("status") != "active":
            return None
        return _secret_store.get(_SECRET_NAME)
