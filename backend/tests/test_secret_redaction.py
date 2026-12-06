"""Property 9 (task 5.3): secrets and the full system prompt never cross a response/storage boundary.

Feature: ai-draft-development-chatbot, Property 9: secret과 원문 prompt는 저장·응답 경계를 넘지 않는다

Fake keys, a fake Gemini/DeepSeek transport, a fake chat provider, moto S3/SSM and an in-memory
secret store. Every handler response, captured log line, and every object written to the bucket
(ledger documents, provenance sidecars, chat turn records, drafts, metadata) is scanned.

**Validates: Requirements 8.8, 9.2, 9.5, 9.6**
"""
import contextlib
import io
import json
import logging
import os
import time
from unittest import mock

import boto3
from hypothesis import HealthCheck, given, settings, strategies as st
from moto import mock_aws

import auth_crypto
import chat_service
import drafting_engine
import gemini_key_store
import provider_adapters
import research_store
import role_markdown_loader
import user_scope

REGION = "us-east-1"
BUCKET = "mablop-secret-scan"
SIGNING_PATH = "/mablop/signing-secret"
SIGNING_VALUE = "test-signing-secret-0123456789abcdef-0123456789"
RUN_ID = "run_" + "a" * 32
SRC_ID = "src_" + "1" * 32
_KEY_CHARS = st.characters(whitelist_categories=(), whitelist_characters=(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"))
_body = st.text(alphabet=st.characters(min_codepoint=0xAC00, max_codepoint=0xD7A3), min_size=2, max_size=20)


def _fake_key(prefix, size):
    return st.text(alphabet=_KEY_CHARS, min_size=size, max_size=size + 12).map(lambda s: prefix + s)


# Distinct, long fake secrets; "ZQ" makes them collide with no fixed test text.
_gemini_key = _fake_key("AIzaZQ", 30)
_deepseek_key = _fake_key("sk-ZQ", 30)

_scenario = st.fixed_dictionaries({
    "gemini_a": _gemini_key, "gemini_b": _gemini_key, "deepseek": _deepseek_key,
    "gemini_mode": st.sampled_from(["ok", "leaky_error", "empty"]),
    "deepseek_mode": st.sampled_from(["ok", "leaky_error"]),
    "chat_mode": st.sampled_from(["ok", "leaky_error"]),
    "title": _body, "message": _body,
})


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@contextlib.contextmanager
def _sandbox():
    env = {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
           "AWS_DEFAULT_REGION": REGION, "MABLOP_BEDROCK_REGION": REGION, "MABLOP_BUCKET": BUCKET,
           "MABLOP_SIGNING_SECRET_SSM_PATH": SIGNING_PATH}
    with mock.patch.dict(os.environ, env), mock_aws():
        boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
        boto3.client("ssm", region_name=REGION).put_parameter(
            Name=SIGNING_PATH, Value=SIGNING_VALUE, Type="SecureString")
        import access_controller

        auth_crypto.reset_cache()
        gemini_key_store.reset_for_tests()
        access_controller._window = None  # the warm-container rate window must not span examples
        try:
            yield
        finally:
            auth_crypto.reset_cache()
            gemini_key_store.reset_for_tests()
            drafting_engine.set_gemini_transport(None)
            provider_adapters.set_deepseek_transport(None)
            chat_service.set_provider(None)


def _make_user(login_id, role):
    import s3store

    record = {
        "v": 1, "userId": "u_" + __import__("hashlib").sha256(login_id.encode()).hexdigest()[:16],
        "loginId": login_id, "name": "테스터", "role": role, "status": "active",
        "password": auth_crypto.hash_password("correct-horse-battery", iterations=1000),
        "createdAt": auth_crypto.to_iso_ms(int(time.time() * 1000)),
        "approvedAt": auth_crypto.to_iso_ms(int(time.time() * 1000)),
        "credentialsChangedAt": auth_crypto.to_iso_ms(int(time.time() * 1000)),
    }
    s3store.put_json(f"users/{record['userId']}/account.json", record)
    s3store.put_json(f"users/_auth/login/{login_id}.json", {"userId": record["userId"], "createdAt": record["createdAt"]})
    token, _ = auth_crypto.sign_token(record["userId"], int(time.time() * 1000))
    return record, token


def _send(handler, token, body):
    response = handler.handler({"headers": {"X-Mablop-Token": token}, "body": json.dumps(body)})
    return response["statusCode"], response["body"]


def _bucket_texts():
    client = boto3.client("s3", region_name=REGION)
    texts = []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
        for obj in page.get("Contents", []):
            texts.append((obj["Key"], client.get_object(Bucket=BUCKET, Key=obj["Key"])["Body"].read().decode("utf-8", "replace")))
    return texts


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(_scenario)
def test_secrets_and_system_prompt_never_leave_the_server_boundary(scenario):
    # Feature: ai-draft-development-chatbot, Property 9: secret과 원문 prompt는 저장·응답 경계를 넘지 않는다
    import handler
    import s3store

    secrets_ = {scenario["gemini_a"], scenario["gemini_b"], scenario["deepseek"]}
    prompts = []  # full prompts the fake providers received; they must never be echoed back
    outputs = []  # (label, text) of every response / log / record that crosses a boundary
    capture = _Capture()
    logging.getLogger().addHandler(capture)
    out, err = io.StringIO(), io.StringIO()
    try:
        with _sandbox(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            admin, admin_token = _make_user("admin-scan", "admin")
            member, member_token = _make_user("member-scan", "member")
            role_text = role_markdown_loader.load_role_markdown()["text"]

            def gemini_transport(prompt, model, api_key, max_tokens):
                prompts.append(prompt)
                assert api_key in secrets_  # the key is only handed over at this boundary
                if scenario["gemini_mode"] == "leaky_error":
                    raise RuntimeError(f"HTTP 401 key={api_key} prompt={prompt}")
                if scenario["gemini_mode"] == "empty":
                    return {"text": ""}
                return {"text": f"# {scenario['title']}\n\n본문 {scenario['title']}"}

            def deepseek_transport(prompt, model, api_key, max_tokens):
                prompts.append(prompt)
                if scenario["deepseek_mode"] == "leaky_error":
                    raise RuntimeError(f"auth failed for {api_key}: {prompt}")
                return {"choices": [{"message": {"content": "# ds\n\n본문"}}]}

            def chat_provider(request):
                prompts.append(request["role"])
                if scenario["chat_mode"] == "leaky_error":
                    raise RuntimeError(f"upstream rejected {scenario['gemini_b']} {request['role']}")
                return {"assistantMessage": "수정했습니다", "markdown": request["markdown"] + "\n\n" + scenario["message"],
                        "provider": "fake", "model": "fake-1", "cost": {"status": "unregistered"}}

            drafting_engine.set_gemini_transport(gemini_transport)
            store = gemini_key_store.InMemorySecretStore()
            store.put("deepseek/api-key", scenario["deepseek"])
            provider_adapters.set_deepseek_transport(deepseek_transport, store)
            chat_service.set_provider(chat_provider)

            # research material so the provenance sidecar is written
            with user_scope.bind(member["userId"]):
                research_store.save_research_bundle(
                    [{"sourceId": SRC_ID, "runId": RUN_ID, "sourceType": "primary-link", "title": "자료",
                      "domain": "example.com", "url": "https://example.com/a", "normalizedUrl": "https://example.com/a",
                      "collectedAt": "2025-01-01T00:00:00.000Z", "status": "succeeded", "errorCode": None,
                      "errorMessage": None, "excerpt": "발췌", "sourceLabel": "fact"}],
                    {"summaryId": "summary_" + "a" * 32, "runId": RUN_ID, "facts": [], "sourceIds": []},
                    {"runId": RUN_ID, "status": "completed", "summaryId": "summary_" + "a" * 32,
                     "requestedAt": "2025-01-01T00:00:00.000Z", "completedAt": None})

            def call(token, body, label):
                status, text = _send(handler, token, body)
                outputs.append((f"{label}:{status}", text))
                return status, json.loads(text)

            # admin key lifecycle (register -> rotate) and metadata views
            call(admin_token, {"action": "admin-gemini-key-register", "apiKey": scenario["gemini_a"]}, "key-register")
            call(admin_token, {"action": "admin-gemini-key-rotate", "apiKey": scenario["gemini_b"]}, "key-rotate")
            call(admin_token, {"action": "admin-gemini-key-status"}, "key-status")
            outputs.append(("key-status-direct", json.dumps(gemini_key_store.status())))
            import provider_policy
            outputs.append(("policy-public", json.dumps(provider_policy.load_policy().public())))

            # drafts through gemini and deepseek (failures may echo keys inside the provider error)
            draft_id = None
            for provider in ("gemini", "deepseek"):
                status, body = call(member_token, {
                    "action": "generate-draft", "draftProvider": provider, "title": scenario["title"],
                    "outline": "개요", "researchRunIds": [RUN_ID]}, f"draft-{provider}")
                if status == 200 and draft_id is None:
                    draft_id = body["draftId"]
                    call(member_token, {"action": "get-result", "kind": "draft", "id": draft_id}, "get-result")
            call(member_token, {"action": "list-drafts"}, "list-drafts")
            call(member_token, {"action": "get-usage"}, "get-usage")

            # chat turns on a stored draft (always create one so the chat path runs)
            if draft_id is None:
                draft_id = "draft-seed"
                with user_scope.bind(member["userId"]):
                    s3store.put_bytes(s3store.user_key(f"generated-posts/{draft_id}.md"), "# 제목\n본문".encode("utf-8"))
            status, created = call(member_token, {"action": "create-draft-session", "draftId": draft_id}, "session-create")
            assert status == 200, created
            sid = created["session"]["sessionId"]
            call(member_token, {"action": "send-chat-turn", "sessionId": sid, "message": scenario["message"],
                                "clientTurnId": "c1"}, "chat-turn")
            call(member_token, {"action": "get-draft-session", "sessionId": sid}, "session-get")
            call(member_token, {"action": "list-draft-sessions"}, "session-list")

            # admin cost summary over the ledger
            month = time.strftime("%Y-%m", time.gmtime(time.time() + 9 * 3600))
            call(admin_token, {"action": "admin-cost-summary", "month": month}, "admin-cost")

            stored = _bucket_texts()
    finally:
        logging.getLogger().removeHandler(capture)

    scanned = list(outputs) + [("stdout", out.getvalue()), ("stderr", err.getvalue())] + \
        [("log", line) for line in capture.lines] + [("s3:" + key, text) for key, text in stored]
    forbidden = [("secret", s) for s in secrets_] + [("system prompt", role_text)] + \
        [("prompt", p) for p in prompts if len(p) >= 20]
    for label, text in scanned:
        for kind, needle in forbidden:
            assert needle not in text, f"{kind} leaked into {label}"
    # the ledger and chat records are part of what was scanned
    keys = [k for k, _ in stored]
    assert any("metadata/usage-" in k for k in keys) or scenario["gemini_mode"] != "ok"
    assert any("/chat/sessions/" in k and "/turns/" in k for k in keys) or scenario["chat_mode"] == "leaky_error"
