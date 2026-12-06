"""Role_Markdown loader (ai-draft-development-chatbot Req 7.1-7.4, 6.5).

Reads the chatbot role document, validates roleId / version / checksum / required sections and
returns the text plus a small metadata object. Any failure is ``configuration_error`` so the chat
flow stops before touching the draft body.

The document location is never taken from user input: the default is the packaged
``prompts/role_markdown/v1.md``; operators may point ``MABLOP_ROLE_MARKDOWN_KEY`` at one object
under an allowlisted S3 prefix (read only, same checks).

Front matter (``---`` block at the top) carries ``roleId``, ``version`` and ``checksum``. The
checksum is ``sha256:`` + SHA-256 of the UTF-8 text after the front matter (CRLF normalized to LF).
"""
import hashlib
import os
import re

from contracts import iso_ms
from errors import MablopError

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts", "role_markdown", "v1.md")
KEY_ENV = "MABLOP_ROLE_MARKDOWN_KEY"
ALLOWED_KEY_PREFIX = "config/role-markdown/"
ALLOWED_ROLE_IDS = frozenset({"draft-editor"})
REQUIRED_SECTIONS = (
    "역할",
    "글쓰기 범위",
    "요청 우선순위",
    "사실·출처 처리",
    "개인정보 보호",
    "금지 행동",
)
MAX_BYTES = 64 * 1024

_VERSION_RE = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}$")
_CHECKSUM_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}\.md$")
_FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.DOTALL)


def _config_error(reason: str) -> MablopError:
    return MablopError("configuration_error", f"Role_Markdown 설정 오류: {reason}")


def checksum_of(body: str) -> str:
    """sha256 checksum string of a role document body (text after the front matter)."""
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _config_key():
    """Optional operator-set S3 key; validated against the allowlist prefix, never user input."""
    key = os.environ.get(KEY_ENV)
    if not key:
        return None
    if not key.startswith(ALLOWED_KEY_PREFIX) or ".." in key or _KEY_RE.fullmatch(key) is None:
        raise _config_error("허용되지 않은 설정 key")
    return key


def _read_raw() -> bytes:
    key = _config_key()
    try:
        if key is None:
            with open(DEFAULT_PATH, "rb") as fh:
                data = fh.read(MAX_BYTES + 1)
        else:
            import s3store

            data = s3store.get_bytes(key)
    except MablopError:
        raise
    except Exception:  # noqa: BLE001 - detail stays in server logs, not the client message
        raise _config_error("문서를 읽을 수 없음") from None
    if len(data) > MAX_BYTES:
        raise _config_error("문서가 너무 큼")
    return data


def _front_matter(text: str):
    match = _FRONT_RE.match(text)
    if match is None:
        raise _config_error("front matter 없음")
    fields = {}
    for line in match.group(1).split("\n"):
        name, sep, value = line.partition(":")
        if not sep:
            raise _config_error("front matter 형식 오류")
        fields[name.strip()] = value.strip()
    return fields, match.group(2)


def _headings(body: str) -> set:
    return {m.group(1).strip() for m in re.finditer(r"^#{1,6}[ \t]+(.+?)[ \t]*$", body, re.MULTILINE)}


def load_role_markdown() -> dict:
    """Return {"roleId","version","checksum","loadedAt","text"}; raise configuration_error otherwise."""
    raw = _read_raw()
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise _config_error("UTF-8이 아님") from None
    fields, body = _front_matter(text)
    role_id = fields.get("roleId")
    version = fields.get("version", "")
    declared = fields.get("checksum", "")
    if role_id not in ALLOWED_ROLE_IDS:
        raise _config_error("허용되지 않은 roleId")
    if _VERSION_RE.fullmatch(version) is None:
        raise _config_error("version 형식 오류")
    if _CHECKSUM_RE.fullmatch(declared) is None:
        raise _config_error("checksum 형식 오류")
    actual = checksum_of(body)
    if actual != declared:
        raise _config_error("checksum 불일치")
    missing = [s for s in REQUIRED_SECTIONS if s not in _headings(body)]
    if missing:
        raise _config_error("필수 섹션 누락: " + ", ".join(missing))
    return {
        "roleId": role_id,
        "version": version,
        "checksum": actual,
        "loadedAt": iso_ms(),
        "text": body.strip(),
    }


def metadata(role: dict) -> dict:
    """The only parts stored with a session or turn: roleId, version, checksum (never the text)."""
    return {"roleId": role["roleId"], "version": role["version"], "checksum": role["checksum"]}
