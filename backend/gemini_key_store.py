"""Administrator Gemini key metadata and secret-storage boundary.

The metadata document is safe to persist at ``users/_auth``.  The key itself is
passed only to the ``SecretStore`` implementation. Production uses
``SsmSecretStore``: one SSM Parameter Store SecureString (encrypted with the
AWS-managed ``aws/ssm`` KMS key) whose path comes from
``MABLOP_GEMINI_KEY_SSM_PATH``. Tests inject ``InMemorySecretStore`` and never
use an operating key.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from datetime import datetime, timezone
from typing import Protocol

import auth_log
import gemini_policy
from errors import MablopError

_METADATA_KEY = "gemini-key-metadata.json"
_SECRET_NAME = "gemini/admin/api-key"
_lock = threading.RLock()
_METADATA_TTL_SECONDS = 60  # other warm containers see rotate/disable within a minute
_TOMBSTONE = "disabled"  # written on disable; the role has no ssm:DeleteParameter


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


class SsmSecretStore:
    """Production store: one SSM SecureString at a fixed path (the ``name`` is ignored).

    ``delete`` overwrites the value with a tombstone instead of deleting, so the
    Lambda role needs only ssm:GetParameter and ssm:PutParameter on that one path.
    The value is never logged or put into an error message.
    """

    def __init__(self, path: str, client=None):
        if not path or not path.startswith("/"):
            raise ValueError("SSM parameter path must start with /")
        self._path = path
        self._client = client

    def _ssm(self):
        if self._client is None:
            import boto3

            region = os.environ.get("MABLOP_BEDROCK_REGION", "us-east-1")
            self._client = boto3.client("ssm", region_name=region)
        return self._client

    def put(self, name: str, secret: str) -> None:
        self._ssm().put_parameter(
            Name=self._path, Value=secret, Type="SecureString", Overwrite=True, Tier="Standard"
        )

    def get(self, name: str) -> str | None:
        client = self._ssm()
        try:
            value = client.get_parameter(Name=self._path, WithDecryption=True)["Parameter"]["Value"]
        except client.exceptions.ParameterNotFound:
            return None
        return None if not value or value == _TOMBSTONE else value

    def delete(self, name: str) -> None:
        self._ssm().put_parameter(
            Name=self._path, Value=_TOMBSTONE, Type="SecureString", Overwrite=True, Tier="Standard"
        )


_secret_store: SecretStore | None = None  # resolved lazily from the environment
_metadata: dict | None = None
_metadata_loaded_at: float = 0.0
_secret_cache: tuple[str, str] | None = None  # (keyFingerprint, secret) for this container


def _store() -> SecretStore:
    """The injected store, else SSM when MABLOP_GEMINI_KEY_SSM_PATH is set, else in-memory."""
    global _secret_store
    if _secret_store is None:
        path = os.environ.get("MABLOP_GEMINI_KEY_SSM_PATH", "")
        _secret_store = SsmSecretStore(path) if path else InMemorySecretStore()
    return _secret_store


def _metadata_key() -> str:
    """Global administrator metadata prefix, never a user-owned data prefix."""
    import s3store
    return s3store.auth_key(_METADATA_KEY)


def _load_metadata() -> dict | None:
    """Metadata cached for a short TTL so rotate/disable reach every warm container."""
    global _metadata, _metadata_loaded_at
    now = time.monotonic()
    if _metadata is not None and now - _metadata_loaded_at < _METADATA_TTL_SECONDS:
        return _metadata
    try:
        import s3store
        found = s3store.read_json_optional(_metadata_key())
        _metadata = found[0] if found else None
        _metadata_loaded_at = now
    except Exception:
        # Unit tests can use the injected fake without configuring S3; keep the last value.
        pass
    return _metadata


def _save_metadata(value: dict) -> None:
    global _metadata, _metadata_loaded_at, _secret_cache
    _metadata = value
    _metadata_loaded_at = time.monotonic()
    _secret_cache = None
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
    global _secret_store, _metadata, _metadata_loaded_at, _secret_cache
    _secret_store = InMemorySecretStore()
    _metadata = None
    _metadata_loaded_at = 0.0
    _secret_cache = None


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
        _store().put(_SECRET_NAME, secret)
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
        _store().put(_SECRET_NAME, secret)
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
        _store().delete(_SECRET_NAME)
        _save_metadata({**current, "status": "disabled"})
        result = _public(_metadata)
    _audit("gemini-key-disable", "ok", actor_id)
    return result


def get_active_secret() -> str | None:
    """Provider-only access; callers must not serialize, log, or persist the result."""
    global _secret_cache
    with _lock:
        current = _load_metadata()
        if not current or current.get("status") != "active":
            return None
        fingerprint = current.get("keyFingerprint")
        # Reuse the decrypted value only while it still matches the current key.
        if _secret_cache is not None and fingerprint and _secret_cache[0] == fingerprint:
            return _secret_cache[1]
        secret = _store().get(_SECRET_NAME)
        if secret and fingerprint and _fingerprint(secret) == fingerprint:
            _secret_cache = (fingerprint, secret)
        return secret
