"""Role_Markdown loader and session/turn wiring (task 4.2; Req 7.1-7.4, 6.5). No real provider or AWS."""
import pytest

import chat_service
import role_markdown_loader as loader
import s3store
from errors import MablopError, STATUS

DRAFT_ID = "draft-abc"


def _doc(role_id="draft-editor", version="1.0.0", sections=loader.REQUIRED_SECTIONS, checksum=None, extra=""):
    body = "# 제목\n\n" + "".join(f"## {s}\n내용\n\n" for s in sections) + extra
    checksum = checksum or loader.checksum_of(body)
    return f"---\nroleId: {role_id}\nversion: {version}\nchecksum: {checksum}\n---\n{body}"


@pytest.fixture
def role_file(tmp_path, monkeypatch):
    path = tmp_path / "role.md"
    monkeypatch.setattr(loader, "DEFAULT_PATH", str(path))
    monkeypatch.delenv(loader.KEY_ENV, raising=False)

    def write(text):
        path.write_bytes(text.encode("utf-8"))

    return write


def test_packaged_v1_loads_with_all_sections():
    role = loader.load_role_markdown()
    assert role["roleId"] == "draft-editor" and role["version"] == "1.0.0"
    assert role["checksum"].startswith("sha256:")
    assert loader.metadata(role) == {"roleId": "draft-editor", "version": "1.0.0", "checksum": role["checksum"]}
    for section in loader.REQUIRED_SECTIONS:
        assert f"## {section}" in role["text"]


def test_crlf_document_has_same_checksum(role_file):
    role_file(_doc())
    lf = loader.load_role_markdown()
    role_file(_doc().replace("\n", "\r\n"))
    assert loader.load_role_markdown()["checksum"] == lf["checksum"]


@pytest.mark.parametrize(
    "text",
    [
        _doc(checksum="sha256:" + "0" * 64),
        _doc(sections=loader.REQUIRED_SECTIONS[:-1]),
        _doc(role_id="other-role"),
        _doc(version="latest"),
        _doc(checksum="md5:abc"),
        "# no front matter\n",
    ],
)
def test_invalid_documents_are_configuration_errors(role_file, text):
    role_file(text)
    with pytest.raises(MablopError) as err:
        loader.load_role_markdown()
    assert err.value.code == "configuration_error"


def test_unreadable_or_non_utf8_is_configuration_error(role_file, tmp_path):
    with pytest.raises(MablopError) as err:  # file was never written
        loader.load_role_markdown()
    assert err.value.code == "configuration_error"
    (tmp_path / "role.md").write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(MablopError) as err:
        loader.load_role_markdown()
    assert err.value.code == "configuration_error"


def test_configuration_error_status_is_mapped():
    assert STATUS["configuration_error"] == 500
    assert MablopError("configuration_error").status == 500


@pytest.mark.parametrize("key", ["users/u_x/secret.md", "config/role-markdown/../auth.md", "config/role-markdown/a.json", "/etc/passwd"])
def test_config_key_outside_allowlist_is_rejected(role_file, monkeypatch, key):
    monkeypatch.setenv(loader.KEY_ENV, key)
    with pytest.raises(MablopError) as err:
        loader.load_role_markdown()
    assert err.value.code == "configuration_error"


def test_allowlisted_config_object_is_read(s3_bucket, role_file, monkeypatch):
    key = loader.ALLOWED_KEY_PREFIX + "v2.md"
    s3store.put_bytes(key, _doc(version="2.0.0").encode("utf-8"))
    monkeypatch.setenv(loader.KEY_ENV, key)
    assert loader.load_role_markdown()["version"] == "2.0.0"
    monkeypatch.setenv(loader.KEY_ENV, loader.ALLOWED_KEY_PREFIX + "missing.md")
    with pytest.raises(MablopError) as err:
        loader.load_role_markdown()
    assert err.value.code == "configuration_error"


# --- chat wiring ---------------------------------------------------------------------------


@pytest.fixture
def svc(s3_bucket, role_file):
    role_file(_doc())
    s3store.put_bytes(s3store.user_key(f"generated-posts/{DRAFT_ID}.md"), "# 제목\n본문".encode("utf-8"))
    calls = []

    def fake(request):
        calls.append(request)
        return {"assistantMessage": "ok", "markdown": request["markdown"] + "\n수정", "provider": "fake", "model": "m"}

    chat_service.set_provider(fake)
    yield calls
    chat_service.set_provider(None)


def _send(sid, cid="c1", text="간결하게"):
    return chat_service.send_chat_turn({"sessionId": sid, "message": text, "clientTurnId": cid}, None)


def test_session_and_turn_store_only_version_and_checksum(svc):
    out = chat_service.create_draft_session({"draftId": DRAFT_ID}, None)
    meta = out["session"]["roleMarkdown"]
    assert set(meta) == {"roleId", "version", "checksum"} and meta["version"] == "1.0.0"
    res = _send(out["session"]["sessionId"])
    turn = res["turn"]
    assert turn["roleMarkdownVersion"] == "1.0.0" and turn["roleMarkdownChecksum"] == meta["checksum"]
    assert "role" not in turn and "내용" not in str(res["session"])


def test_role_text_reaches_provider_request(svc):
    sid = chat_service.create_draft_session({"draftId": DRAFT_ID}, None)["session"]["sessionId"]
    _send(sid)
    assert "## 역할" in svc[0]["role"]


def test_body_cannot_choose_role_path(svc):
    sid = chat_service.create_draft_session({"draftId": DRAFT_ID, "rolePath": "/etc/passwd"}, None)["session"]["sessionId"]
    _send(sid)
    assert "passwd" not in svc[0]["role"]


def test_broken_role_blocks_create_and_leaves_body_unchanged(svc, role_file):
    sid = chat_service.create_draft_session({"draftId": DRAFT_ID}, None)["session"]["sessionId"]
    role_file(_doc(checksum="sha256:" + "1" * 64))
    with pytest.raises(MablopError) as err:
        _send(sid)
    assert err.value.code == "configuration_error"
    assert svc == []  # provider never called
    got = chat_service.get_draft_session({"sessionId": sid}, None)
    assert got["markdown"] == "# 제목\n본문" and got["session"]["latestTurnNo"] == 0
    with pytest.raises(MablopError) as err:
        chat_service.create_draft_session({"draftId": DRAFT_ID}, None)
    assert err.value.code == "configuration_error"
