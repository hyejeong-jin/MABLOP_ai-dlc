"""Handler-level Gemini administrator action and authorization contracts."""
import importlib
import json

import gemini_key_store
import pytest

KEY = "AIza" + "K9_x" * 10


def _event(body, token):
    return {"headers": {"X-Mablop-Token": token}, "body": json.dumps(body)}


def _json(response):
    return json.loads(response["body"])


@pytest.fixture
def handler_with_store(s3_bucket, signing_secret, create_user, make_session_token):
    gemini_key_store.reset_for_tests()
    gemini_key_store.set_secret_store(gemini_key_store.InMemorySecretStore())
    import access_controller
    import handler
    importlib.reload(access_controller)
    importlib.reload(handler)
    admin = create_user("gemini-admin", role="admin")
    member = create_user("gemini-member", role="member")
    return handler, make_session_token(admin["userId"]), make_session_token(member["userId"])


def test_admin_key_lifecycle_returns_metadata_only(handler_with_store):
    handler, admin_token, _ = handler_with_store
    status = handler.handler(_event({"action": "admin-gemini-key-status"}, admin_token))
    assert status["statusCode"] == 200
    assert _json(status)["configured"] is False

    registered = handler.handler(_event({"action": "admin-gemini-key-register", "apiKey": KEY}, admin_token))
    payload = _json(registered)
    assert registered["statusCode"] == 200
    assert payload["status"] == "active"
    assert KEY not in registered["body"]

    rotated = handler.handler(_event({"action": "admin-gemini-key-rotate", "apiKey": KEY + "A"}, admin_token))
    assert rotated["statusCode"] == 200
    assert KEY not in rotated["body"]

    disabled = handler.handler(_event({"action": "admin-gemini-key-disable"}, admin_token))
    assert disabled["statusCode"] == 200
    assert _json(disabled)["status"] == "disabled"


def test_member_cannot_use_key_action_even_with_admin_body_fields(handler_with_store):
    handler, _, member_token = handler_with_store
    response = handler.handler(_event({
        "action": "admin-gemini-key-register",
        "role": "admin",
        "userId": "u_fedcba9876543210",
        "apiKey": KEY,
    }, member_token))
    assert response["statusCode"] == 403
    assert _json(response)["error"]["code"] == "forbidden"
    assert KEY not in response["body"]


def test_action_contracts_are_dispatchable_and_admin_only(handler_with_store):
    handler, _, _ = handler_with_store
    import access_controller
    import contracts
    actions = {
        "admin-gemini-key-status",
        "admin-gemini-key-register",
        "admin-gemini-key-rotate",
        "admin-gemini-key-disable",
    }
    assert actions <= contracts.NEW_ACTIONS
    assert actions <= set(handler.DISPATCH)
    assert actions <= access_controller.ADMIN_ONLY_ACTIONS
