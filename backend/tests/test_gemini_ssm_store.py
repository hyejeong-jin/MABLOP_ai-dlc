"""SsmSecretStore: the production Gemini key store backed by one SSM SecureString."""
import boto3
import pytest
from moto import mock_aws

import gemini_key_store

KEY = "AIza" + "A1" * 20
PATH = "/mablop/gemini-api-key"


@pytest.fixture
def ssm(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("ssm", region_name="us-east-1")
        gemini_key_store.reset_for_tests()
        gemini_key_store.set_secret_store(gemini_key_store.SsmSecretStore(PATH, client=client))
        yield client
    gemini_key_store.reset_for_tests()


def test_register_writes_a_secure_string_and_returns_metadata_only(ssm):
    result = gemini_key_store.register(KEY, "u_0123456789abcdef")
    param = ssm.get_parameter(Name=PATH, WithDecryption=True)["Parameter"]
    assert param["Type"] == "SecureString" and param["Value"] == KEY
    assert KEY not in repr(result)
    assert gemini_key_store.get_active_secret() == KEY


def test_rotate_overwrites_and_disable_writes_a_tombstone(ssm):
    gemini_key_store.register(KEY, "u_0123456789abcdef")
    assert gemini_key_store.get_active_secret() == KEY
    new_key = "AIza" + "B2" * 20
    gemini_key_store.rotate(new_key, "u_0123456789abcdef")
    assert gemini_key_store.get_active_secret() == new_key
    gemini_key_store.disable("u_0123456789abcdef")
    assert gemini_key_store.get_active_secret() is None
    # No delete permission is needed: the parameter still exists with a tombstone value.
    assert ssm.get_parameter(Name=PATH, WithDecryption=True)["Parameter"]["Value"] == "disabled"


def test_missing_parameter_reads_as_none(ssm):
    store = gemini_key_store.SsmSecretStore(PATH, client=ssm)
    assert store.get("gemini/admin/api-key") is None


def test_env_path_selects_the_ssm_store(monkeypatch):
    gemini_key_store.reset_for_tests()
    monkeypatch.setattr(gemini_key_store, "_secret_store", None)
    monkeypatch.setenv("MABLOP_GEMINI_KEY_SSM_PATH", PATH)
    assert isinstance(gemini_key_store._store(), gemini_key_store.SsmSecretStore)
    gemini_key_store.reset_for_tests()


def test_relative_path_is_rejected():
    with pytest.raises(ValueError):
        gemini_key_store.SsmSecretStore("mablop/gemini")