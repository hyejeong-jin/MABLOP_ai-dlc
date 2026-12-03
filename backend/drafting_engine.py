"""Drafting_Engine (FR-2, Req 2, 4): retrieve, build prompt, generate Draft.

Steps 6-8 (design): invoke the quality Korean text-gen model, normalize
`![img-N]` placeholders, store Markdown under generated-posts/, return it.
Retrieval + prompt build live in retrieval.py / prompt_builder.py; the stubs
here delegate so 9.8 can compose embed->retrieve->prompt->generate.
"""
import os
import re
import uuid

from botocore.exceptions import ClientError

import auth_log
import auth_messages
import bedrock
import draft_history
import gemini_key_store
import gemini_policy
import image_analyzer
import index_store
import prompt_builder
import retrieval
import s3store
import style_profile
import usage_meter
import user_scope
from errors import MablopError

_MAX_IMAGES = 10  # 10-image cap (Req 3.7, 7.4)
_DRAFT_PREFIX = "generated-posts/"  # relative; stored under s3store.user_key(...) (Req 8.4)
_PROFILE_KEY = "style-profile/profile.json"  # relative Style_Profile location (Req 1.6, 2.5, 8.3)
# A read of a missing key may come back as 403 when the role has no ListBucket (design: read_json_optional).
_MISSING_CODES = {"NoSuchKey", "404", "NotFound", "AccessDenied", "403"}

_TEXT_MODEL_ENV = "MABLOP_TEXT_MODEL"  # quality Korean text-gen (Design tiering, Req 2.7)
# Locked in decisions.md: Claude Sonnet 4.5 (quality Korean text-gen, us-east-1).
_DEFAULT_TEXT_MODEL = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"

# Draft tiers (Req 15.1). Passed in by the handler from the server-side authorize() result only.
TIER_QUALITY = "quality"
TIER_LITE = "lite"
TIERS = (TIER_QUALITY, TIER_LITE)
_LITE_MODEL_ENV = "MABLOP_LITE_MODEL"  # low-cost model for members without a Grant
# Claude Haiku 4.5, US inference profile (single source; handler._research_model reuses it).
_DEFAULT_LITE_MODEL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

_TOP_K_ENV = "MABLOP_TOP_K"  # Top_K retrieval cap (Req 2.4, 7.2)
_DEFAULT_TOP_K = 8

# Matches a single ![img-N] placeholder (N = 1+ digits).
_MAX_RESEARCH_IDS = 20  # cap on infoSourceIds / vocIds per request
_MAX_EXCERPT_CHARS = 2000  # per source / VOC excerpt in the research area
_MAX_RESEARCH_CHARS = 12000  # total research area input

_PROVENANCE_SUFFIX = ".provenance.json"  # sidecar next to generated-posts/<draftId>.md

_PLACEHOLDER_RE = re.compile(r"!\[img-(\d+)\]")


def cosine_top_k(query, matrix, k: int) -> list:
    """Delegate to retrieval.cosine_top_k (2.3, 2.4, 7.2)."""
    return retrieval.cosine_top_k(query, matrix, k)


def build_prompt(profile: dict, chunks: list, inputs: dict) -> str:
    """Delegate to prompt_builder.build_prompt (2.6, 6.5, 7.1)."""
    inputs = inputs or {}
    return prompt_builder.build_prompt(
        profile,
        chunks,
        inputs.get("title"),
        inputs.get("outline"),
        inputs.get("notes"),
        inputs.get("captions"),
        inputs.get("token_cap"),
        research_context=inputs.get("research_context"),
    )


def _text_model() -> str:
    """Quality Korean text-gen model id from env; locked default in decisions.md D14."""
    return os.environ.get(_TEXT_MODEL_ENV, _DEFAULT_TEXT_MODEL)


def _lite_model() -> str:
    """Lite-tier model id from env MABLOP_LITE_MODEL, else the Haiku default."""
    return os.environ.get(_LITE_MODEL_ENV) or _DEFAULT_LITE_MODEL


def _model_for_tier(tier: str) -> str:
    """The text model for a tier: lite -> MABLOP_LITE_MODEL, anything else -> the quality model."""
    return _lite_model() if tier == TIER_LITE else _text_model()


def _extract_text(resp) -> str:
    """Pull generated Markdown from a Bedrock text-gen response (shape-tolerant)."""
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        # Common shapes: {"outputText"}, Messages API {"content":[{"text"}]},
        # completion/generation keys, or {"results":[{"outputText"}]}.
        for key in ("outputText", "completion", "generation", "text"):
            val = resp.get(key)
            if isinstance(val, str):
                return val
        content = resp.get("content")
        if isinstance(content, list):
            return "".join(
                b.get("text", "") for b in content if isinstance(b, dict)
            )
        results = resp.get("results")
        if isinstance(results, list) and results and isinstance(results[0], dict):
            return results[0].get("outputText", "") or ""
    return ""


def _caption_terms(caption: str) -> list[str]:
    """Extract useful Korean/Latin terms for contextual image placement."""
    return [term for term in re.findall(r"[0-9A-Za-z\uAC00-\uD7A3]{2,}", str(caption or ""))]


def _insert_by_caption(text: str, number: int, caption: str, image_names=None) -> str:
    """Insert one filename-aware image marker near matching context."""
    marker = _image_marker(number, image_names)
    terms = _caption_terms(caption)
    lines = text.splitlines()
    # Prefer headings: they identify the image's section without disrupting prose.
    for heading_only in (True, False):
        for i, line in enumerate(lines):
            if heading_only and not line.lstrip().startswith("#"):
                continue
            if any(term.casefold() in line.casefold() for term in terms):
                lines.insert(i + 1, marker)
                return "\n".join(lines)
    # Do not append uncontextualized markers at the document end.
    return text


def _image_marker(number: int, image_names=None) -> str:
    """Render a stable marker with the original attachment filename when known."""
    name = image_names.get(number) if isinstance(image_names, dict) else None
    return f"![img-{number}]({name})" if name else f"![img-{number}]"


def normalize_placeholders(
    markdown: str,
    image_count: int,
    captions: dict | list | None = None,
    image_names: dict | None = None,
) -> str:
    """Keep valid markers and place missing images near matching caption context.

    When captions are supplied (the real generate-draft path), missing markers
    are inserted near matching headings/lines and never dumped at the end.
    Legacy direct calls without captions retain the old append fallback for
    compatibility with the pure placeholder tests.
    """
    k = max(0, min(int(image_count), _MAX_IMAGES))
    text = markdown or ""
    seen = set()

    def _repl(m):
        n = int(m.group(1))
        if n < 1 or n > k or n in seen:
            return ""
        seen.add(n)
        return _image_marker(n, image_names)

    text = _PLACEHOLDER_RE.sub(_repl, text)
    missing = [n for n in range(1, k + 1) if n not in seen]

    if captions is None:
        if missing:
            tail = "\n\n" + "\n\n".join(_image_marker(n, image_names) for n in missing)
            text = (text.rstrip("\n") + tail) if text.strip() else tail.lstrip("\n")
        return text

    for number in missing:
        caption = captions.get(number, "") if isinstance(captions, dict) else (
            captions[number - 1] if number - 1 < len(captions) else ""
        )
        placed = _insert_by_caption(text, number, caption, image_names)
        if placed != text:
            text = placed
    return text


# Injectable transport for tests. Production wiring may replace this with a Gemini SDK adapter.
_gemini_transport = None


def set_gemini_transport(transport) -> None:
    """Inject a fake Gemini transport; the transport receives the key only at this boundary."""
    global _gemini_transport
    _gemini_transport = transport


def gemini_generate(prompt: str, model_id: str, max_tokens: int = 4096) -> str:
    """Call Gemini through the server-side key boundary, never returning or storing the key."""
    key = gemini_key_store.get_active_secret()
    if not key:
        raise MablopError("provider_unavailable", "Gemini provider is unavailable")
    transport = _gemini_transport
    if transport is None:
        raise MablopError("provider_unavailable", "Gemini provider is unavailable")
    if callable(transport):
        response = transport(prompt=prompt, model=model_id, api_key=key, max_tokens=max_tokens)
    elif hasattr(transport, "generate"):
        response = transport.generate(prompt=prompt, model=model_id, api_key=key, max_tokens=max_tokens)
    else:
        raise MablopError("provider_unavailable", "Gemini provider is unavailable")
    text = _extract_text(response)
    if not text:
        usage_meter.record_provider_call("gemini", model_id, failed=True)
        raise MablopError("provider_schema_invalid", "Gemini provider returned no draft")
    usage_meter.record_provider_call(
        "gemini", model_id, input_tokens=max(1, len(prompt) // 4), output_tokens=max(1, len(text) // 4)
    )
    return text


def generate_from_prompt(
    prompt: str,
    image_count: int,
    draft_id: str = None,
    captions=None,
    image_names: dict | None = None,
    title: str | None = None,
    tier: str = TIER_QUALITY,
    provider: str = "bedrock",
) -> dict:
    """Generate+normalize+store a Draft from an assembled prompt (2.7,2.8,2.9,3.6,3.7,4.1,4.2).

    Invokes the quality Korean text model, parses the Markdown, normalizes
    `![img-N]` placeholders to each supplied index 1..K (K<=10) exactly once,
    stores it under users/{id}/generated-posts/<draftId>.md (the full key is
    returned as `draftKey`), then records it in the Draft_Index. A failed index
    update never fails the generation (Req 22.4; design D20).
    """
    model_id = _model_for_tier(tier) if provider == "bedrock" else gemini_policy.draft_model()
    raw = bedrock.text_generate(prompt, model_id) if provider == "bedrock" else gemini_generate(prompt, model_id)
    markdown = normalize_placeholders(
        raw, image_count, captions=captions, image_names=image_names
    )

    draft_id = draft_id or "draft-" + uuid.uuid4().hex
    draft_key = s3store.user_key(_DRAFT_PREFIX + draft_id + ".md")
    s3store.put_bytes(draft_key, markdown.encode("utf-8"), content_type="text/markdown")

    try:
        draft_history.record(draft_id, title, markdown)
    except Exception as err:  # noqa: BLE001 - the draft is stored; list-drafts back-fills the entry (Req 22.4, 22.6)
        auth_log.log("draft-record", f"error:{type(err).__name__}", _acting_user_id())

    result = {"draftId": draft_id, "markdown": markdown, "draftKey": draft_key}
    if provider == "gemini":
        result.update({"provider": provider, "model": model_id, "cache": {"hit": False},
                       "cost": {"status": "unregistered"}})
    return result


def _acting_user_id():
    """Bound userId for the audit log; None if unavailable (logging must never fail the draft)."""
    try:
        return user_scope.current_user_id()
    except Exception:  # noqa: BLE001
        return None


def _top_k() -> int:
    """Top_K from env; default _DEFAULT_TOP_K; fall back on bad/non-positive."""
    try:
        val = int(os.environ.get(_TOP_K_ENV, _DEFAULT_TOP_K))
    except ValueError:
        return _DEFAULT_TOP_K
    return val if val > 0 else _DEFAULT_TOP_K


def _caption_key(image_key: str) -> str:
    """images/<imgId>.<ext> -> images/<imgId>.json (matches Image_Analyzer)."""
    return image_key.rsplit(".", 1)[0] + ".json"


def _load_image_meta(image_keys: list) -> dict:
    """Map {1-based index: meta dict} from stored images/<imgId>.json; skip missing."""
    metas = {}
    for i, key in enumerate(image_keys, start=1):
        try:
            meta = s3store.get_json(_caption_key(key))
        except Exception:  # noqa: BLE001 - missing metadata json is tolerable
            continue
        if isinstance(meta, dict):
            metas[i] = meta
    return metas


def _captions_from_meta(metas: dict) -> dict:
    """Map {index: caption} for entries that have a caption."""
    return {i: m["caption"] for i, m in metas.items() if m.get("caption")}


def _load_captions(image_keys: list) -> dict:
    """Map {1-based index: caption} from stored images/<imgId>.json; skip missing."""
    return _captions_from_meta(_load_image_meta(image_keys))


def _image_names(image_keys: list, metas: dict) -> dict:
    """Marker filenames: the sanitized original filename saved at upload, else the key's last segment.

    Only a filename is ever returned, never the users/{id}/images/ prefix (Req 8.6, 17.3).
    """
    names = {}
    for i, key in enumerate(image_keys, start=1):
        original = image_analyzer.safe_filename((metas.get(i) or {}).get("filename"))
        names[i] = original or image_analyzer.safe_filename(key.rsplit("/", 1)[-1]) or ""
    return names


def _load_profile() -> dict:
    """Load the acting user's style-profile/profile.json; tolerate missing -> {} (2.5, 8.3)."""
    try:
        prof = s3store.get_json(s3store.user_key(_PROFILE_KEY))
    except Exception:  # noqa: BLE001 - no profile yet is tolerable
        return {}
    return prof if isinstance(prof, dict) else {}


def _valid_profile(profile) -> bool:
    """A usable Style_Profile is a dict with at least one non-empty value."""
    return isinstance(profile, dict) and any(
        v not in (None, "", [], {}) for v in profile.values()
    )


def _retrieve_chunks(query_text: str) -> list:
    """Embed query, cosine Top_K over the stored index, map rows -> chunk texts (2.2-2.4)."""
    try:
        matrix, row_map = index_store.load_index()
    except ClientError as err:
        if str(err.response.get("Error", {}).get("Code", "")) in _MISSING_CODES:
            return None  # nothing learned yet: write in a general style (caller flags it)
        raise
    query = bedrock.embed(query_text)
    import numpy as np

    hits = retrieval.cosine_top_k(np.asarray(query, dtype=np.float32), matrix, _top_k())
    chunks = []
    for row, _score in hits:
        entry = row_map.get(str(row))
        if entry and entry.get("text"):
            chunks.append(entry["text"])
    return chunks


def _input_text(title, outline, notes) -> str:
    """Assemble embed input from the author's drafting inputs (2.2)."""
    return "\n".join(p for p in (title, outline, notes) if p)


def _id_list(value, field: str) -> list:
    """Validate an optional list of identifier strings (deduped, order kept)."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > _MAX_RESEARCH_IDS:
        raise MablopError("bad_request", f"{field} must be a list of at most {_MAX_RESEARCH_IDS} ids")
    out = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise MablopError("bad_request", f"{field} must contain non-empty strings")
        if item not in out:
            out.append(item)
    return out


def load_research_context(run_id=None, info_source_ids=None, voc_ids=None):
    """Load the acting user's research/VOC material for the information area only.

    Returns None when nothing was requested (legacy behavior). Reads go through
    the user-scoped stores, so another user's ids behave like missing records
    (not_found). Nothing here is written to Style_Profile, Vector_Index,
    Post_Chunk or raw-posts (Req 6.2).
    """
    if run_id is not None and (not isinstance(run_id, str) or not run_id):
        raise MablopError("bad_request", "researchRunId must be a non-empty string")
    source_ids = _id_list(info_source_ids, "infoSourceIds")
    vocs = _id_list(voc_ids, "vocIds")
    if not run_id and not source_ids and not vocs:
        return None

    import research_store
    import voc_store

    summary = None
    sources = []
    run_status = None
    if run_id:
        run = research_store.get_research_run(run_id)
        run_status = run.get("status")
        if run.get("summaryId"):
            summary = research_store.get_research_summary(run["summaryId"])
        if not source_ids:
            sources = research_store.list_info_sources(run_id)
    for sid in source_ids:
        sources.append(research_store.get_info_source(sid))

    seen, picked, total = set(), [], 0
    for src in sources:
        sid = src.get("sourceId")
        if sid in seen or src.get("status") in ("failed", "skipped"):
            continue
        seen.add(sid)
        excerpt = str(src.get("excerpt") or "")[:_MAX_EXCERPT_CHARS]
        excerpt = excerpt[: max(0, _MAX_RESEARCH_CHARS - total)]
        total += len(excerpt)
        picked.append({
            "sourceId": sid, "title": src.get("title"), "domain": src.get("domain"),
            "url": src.get("url"),
            "sourceLabel": src.get("sourceLabel") or "fact", "excerpt": excerpt,
        })

    voc_items = []
    for vid in vocs:
        record = voc_store.get_voc(vid)
        body = str(record.get("body") or "")[:_MAX_EXCERPT_CHARS]
        body = body[: max(0, _MAX_RESEARCH_CHARS - total)]
        total += len(body)
        voc_items.append({"vocId": vid, "body": body, "sourceLabel": "user-input"})

    return {"summary": summary, "sources": picked, "voc": voc_items,
            "runId": run_id or None, "runStatus": run_status}


def build_provenance(draft_id, markdown, research_context, general_style, created_at=None, provider="bedrock", model=None, cache=None, cost=None) -> dict:
    """Provenance record for a draft that used research/VOC input (Req 6.3, 9.4, 13.4).

    A fact segment needs a sourceId that is among the loaded sources; otherwise
    the statement is downgraded to unverified. The draft body is always generated.
    """
    import datetime

    ctx = research_context or {}
    sources = ctx.get("sources") or []
    valid = {s["sourceId"] for s in sources}
    summary = ctx.get("summary") or {}
    segments = []

    def _text(item):
        return str((item.get("text") if isinstance(item, dict) else item) or "").strip()

    for item in summary.get("facts") or []:
        text = _text(item)
        raw_ids = (item.get("sourceIds") if isinstance(item, dict) else None) or []
        ids = [i for i in raw_ids if i in valid]
        if text:
            segments.append({"label": "fact" if ids else "unverified", "text": text, "sourceIds": ids})
    for item in summary.get("generatedInterpretation") or []:
        if _text(item):
            segments.append({"label": "generated", "text": _text(item), "sourceIds": []})
    for item in summary.get("unverified") or []:
        if _text(item):
            segments.append({"label": "unverified", "text": _text(item), "sourceIds": []})
    for voc in ctx.get("voc") or []:
        if voc.get("body"):
            segments.append({"label": "user-input", "text": voc["body"], "sourceIds": []})
    segments.append({"label": "generated", "text": markdown, "sourceIds": []})

    return {
        "draftId": draft_id,
        "researchRunId": ctx.get("runId"),
        "researchStatus": ctx.get("runStatus"),
        "sources": [
            {k: s.get(k) for k in ("sourceId", "title", "domain", "url", "sourceLabel")} for s in sources
        ],
        "vocIds": [v["vocId"] for v in ctx.get("voc") or []],
        "segments": segments,
        "generalStyle": bool(general_style),
        "provider": provider,
        "model": model,
        "cache": cache or {"hit": False},
        "cost": cost or {"status": "estimated" if provider == "bedrock" else "unregistered"},
        "createdAt": created_at or datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def _provenance_key(draft_id) -> str:
    return s3store.user_key(_DRAFT_PREFIX + str(draft_id) + _PROVENANCE_SUFFIX)


_MAX_MATERIAL_CHARS = 8000  # pasted material cap (23.2)


def _material_entry(payload: dict):
    """The author's pasted material as a user-input information item, or None when absent."""
    raw = payload.get("materialText")
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or len(raw) > _MAX_MATERIAL_CHARS:
        raise MablopError("bad_request", "materialText must be a string of at most 8000 characters")
    text = raw.strip()
    if not text:
        return None
    return {"vocId": "pasted-material", "body": text, "sourceLabel": "user-input"}


def generate_draft(payload: dict, tier: str = TIER_QUALITY, provider: str | None = None) -> dict:
    """Full generate-draft flow (2.1-2.9, 3.6-3.7, 4.1-4.2; Design Drafting Flow).

    embed input -> cosine Top_K -> load profile -> build prompt -> generate ->
    placeholder-validate -> store -> synchronous return. Composes existing
    modules; adds no retrieval/prompt logic of its own.

    `tier` comes from the server-side authorize() result. lite uses the lite model and one slot of
    the monthly lite quota (Req 15.1, 15.2); quality is unchanged and never touches the quota.
    """
    if tier not in TIERS:
        raise MablopError("internal_error")
    payload = payload or {}
    provider = gemini_policy.validate_draft_provider(
        provider if provider is not None else payload.get("draftProvider")
    )
    if provider == "gemini":
        policy = gemini_policy.gemini_draft_policy()
        if not policy["enabled"] or not policy["budget"].get("available", True):
            raise MablopError("quota_exceeded", "Gemini draft budget is unavailable")
    raw_keys = payload.get("imageKeys") or []
    # Only the acting user's own image keys are accepted; nothing is read before this check (Req 8.7).
    s3store.assert_own_image_keys(raw_keys)
    image_keys = raw_keys[:_MAX_IMAGES]

    # Optional research material: validated/owned before any Bedrock call; None => legacy flow.
    research_context = load_research_context(
        payload.get("researchRunId"), payload.get("infoSourceIds"), payload.get("vocIds")
    )
    # Text the author pasted from a search result (e.g. Google AI overview): information area only (23.2).
    material = _material_entry(payload)
    if material is not None:
        if research_context is None:
            research_context = {"summary": None, "sources": [], "voc": [], "runId": None, "runStatus": None}
        research_context["voc"] = list(research_context["voc"]) + [material]

    # A lite draft takes its quota slot before any Bedrock call; a failed generation gives it back.
    remaining = usage_meter.reserve_lite_draft() if tier == TIER_LITE and provider == "bedrock" else None
    try:
        result = _generate_for_request(payload, image_keys, research_context, tier, provider)
    except Exception:
        if tier == TIER_LITE and provider == "bedrock":
            usage_meter.release_lite_draft()
        if provider == "gemini" and gemini_policy.fallback_allowed(
            payload.get("allowProviderFallback"),
            policy=payload.get("_geminiFallbackPolicy"),
        ) and payload.get("_bedrockFallbackAuthorized", False):
            fallback_payload = dict(payload)
            fallback_payload.pop("draftProvider", None)
            result = _generate_for_request(fallback_payload, image_keys, research_context, tier, "bedrock")
            result["providerFallback"] = {"from": "gemini", "to": "bedrock"}
        else:
            raise
    result["tier"] = tier
    if remaining is not None:
        result["liteRemaining"] = remaining
    return result


def _generate_for_request(payload: dict, image_keys: list, research_context, tier: str, provider: str = "bedrock") -> dict:
    """Retrieve, build the prompt, generate and store one validated draft request (see generate_draft)."""
    title = payload.get("title")
    outline = payload.get("outline")
    notes = payload.get("notes")
    metas = _load_image_meta(image_keys)
    captions = _captions_from_meta(metas)
    image_names = _image_names(image_keys, metas)
    retrieved = _retrieve_chunks(_input_text(title, outline, notes))
    profile = _load_profile()
    # General style when no valid profile or no retrieval result (Req 8.1); research/VOC
    # still go to the information area only (Req 8.3).
    general_style = not retrieved or not _valid_profile(profile)
    chunks = [] if general_style else retrieved
    if general_style:
        profile = {}

    prompt = prompt_builder.build_prompt(
        profile, chunks, title, outline, notes, captions,
        prompt_builder.token_cap_from_env(),
        research_context=research_context,
        general_style=general_style,
    )

    result = generate_from_prompt(
        prompt,
        image_count=len(image_keys),
        captions=captions,
        image_names=image_names,
        title=title,
        tier=tier,
        provider=provider,
    )
    result["topK"] = len(chunks)
    result["generalStyle"] = general_style
    if research_context is not None:  # additive only; absent for legacy requests
        result["researchSourceIds"] = [s["sourceId"] for s in research_context["sources"]]
        result["vocIds"] = [v["vocId"] for v in research_context["voc"]]
        provenance = build_provenance(
            result["draftId"], result["markdown"], research_context, general_style,
            provider=provider, model=result.get("model") or (_model_for_tier(tier) if provider == "bedrock" else gemini_policy.draft_model()),
            cache=result.get("cache"), cost=result.get("cost"),
        )
        s3store.put_json(_provenance_key(result["draftId"]), provenance)
        result["researchRunId"] = research_context.get("runId")
        result["provenance"] = provenance
    return result


def get_result(payload: dict) -> dict:
    """get-result for kind 'draft': return stored Markdown from generated-posts/<id>.md (4.1, 4.2)."""
    draft_id = (payload or {}).get("id")
    if not draft_id:
        raise ValueError("get-result requires an 'id'")
    # Only the acting user's prefix is read, so another user's draft id behaves like a missing draft (Req 8.5).
    key = s3store.user_key(_DRAFT_PREFIX + str(draft_id) + ".md")
    try:
        markdown = s3store.get_bytes(key).decode("utf-8")
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
            raise MablopError("not_found", auth_messages.DRAFT_NOT_FOUND) from None
        raise
    out = {"status": "ready", "markdown": markdown}
    found = s3store.read_json_optional(_provenance_key(draft_id))
    if found is not None and isinstance(found[0], dict):
        out["provenance"] = found[0]
    return out
