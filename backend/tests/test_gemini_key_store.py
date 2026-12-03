"""Unit tests for the metadata/secret-store boundary."""
import gemini_key_store
import pytest
from errors import MablopError


KEY = "AIza" + "A1_b2-C3" * 5


@pytest.fixture(autouse=True)
def isolated_store():
    gemini_key_store.reset_for_tests()
    yield
    gemini_key_store.reset_for_tests()


def test_register_returns_allowlisted_metadata_and_keeps_secret_opaque(capsys):
    fake = gemini_key_store.InMemorySecretStore()
    gemini_key_store.set_secret_store(fake)

    result = gemini_key_store.register(KEY, "u_0123456789abcdef")
    output = capsys.readouterr().out

    assert result["configured"] is True
    assert result["status"] == "active"
    assert result["keyFingerprint"]
    assert KEY not in repr(result)
    assert KEY not in output
    assert fake.get("gemini/admin/api-key") == KEY
    assert set(result) == {"configured", "status", "createdAt", "rotatedAt", "lastUsedAt", "keyFingerprint"}


def test_rotate_changes_fingerprint_and_disable_deletes_secret():
    fake = gemini_key_store.InMemorySecretStore()
    gemini_key_store.set_secret_store(fake)
    first = gemini_key_store.register(KEY, "u_0123456789abcdef")
    second_key = "AIza" + "Z9" * 20
    rotated = gemini_key_store.rotate(second_key, "u_0123456789abcdef")

    assert rotated["status"] == "active"
    assert rotated["keyFingerprint"] != first["keyFingerprint"]
    assert fake.get("gemini/admin/api-key") == second_key
    disabled = gemini_key_store.disable("u_0123456789abcdef")
    assert disabled["configured"] is True and disabled["status"] == "disabled"
    assert fake.get("gemini/admin/api-key") is None
    assert gemini_key_store.get_active_secret() is None


@pytest.mark.parametrize("value", ["", "too-short", "AIza with spaces", "sk-not-gemini"])
def test_key_format_is_rejected_without_echoing_secret(value, capsys):
    with pytest.raises(MablopError) as error:
        gemini_key_store.register(value, "u_0123456789abcdef")
    assert error.value.code == "validation_error"
    if value:
        assert value not in error.value.message
        assert value not in capsys.readouterr().out
    else:
        capsys.readouterr()
