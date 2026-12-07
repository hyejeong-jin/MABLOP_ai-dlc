"""Drafting_Engine (FR-2, Req 2, 4): retrieve, build prompt, generate Draft.

Steps 6-8 (design): invoke the quality Korean text-gen model, normalize
`![img-N]` placeholders, store Markdown under generated-posts/, return it.
Retrieval + prompt build live in retrieval.py / prompt_builder.py; the stubs
here delegate so 9.8 can compose embed->retrieve->prompt->generate.
"""
import contextlib
import contextvars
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
import provider_adapters
import provider_policy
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


def _active_gemini_transport():
    """The injected transport, else the HTTPS transport when the production key store is wired."""
    if _gemini_transport is not None:
        return _gemini_transport
    import os

    if os.environ.get("MABLOP_GEMINI_KEY_SSM_PATH"):
        import gemini_http

        return gemini_http.generate
    return None


def gemini_generate(prompt: str, model_id: str, max_tokens: int = 4096) -> str:
    """Call Gemini through the server-side key boundary, never returning or storing the key."""
    key = gemini_key_store.get_active_secret()
    if not key:
        raise MablopError("provider_unavailable", "Gemini provider is unavailable")
    transport = _active_gemini_transport()
    if transport is None:
        raise MablopError("provider_unavailable", "Gemini provider is unavailable")
    try:
        if callable(transport):
            response = transport(prompt=prompt, model=model_id, api_key=key, max_tokens=max_tokens)
        elif hasattr(transport, "generate"):
            response = transport.generate(prompt=prompt, model=model_id, api_key=key, max_tokens=max_tokens)
        else:
            raise MablopError("provider_unavailable", "Gemini provider is unavailable")
    except MablopError:
        raise
    except Exception:  # noqa: BLE001 - transport text may echo the API key or the full prompt
        usage_meter.record_provider_call("gemini", model_id, failed=True)
        raise MablopError("provider_error", "Gemini provider call failed", retryable=True) from None
    text = _extract_text(response)
    if not text:
        usage_meter.record_provider_call("gemini", model_id, failed=True)
        raise MablopError("provider_schema_invalid", "Gemini provider returned no draft")
    usage_meter.record_provider_call(
        "gemini", model_id, input_tokens=max(1, len(prompt) // 4), output_tokens=max(1, len(text) // 4)
    )
    return text


def deepseek_generate(prompt: str, model_id: str, max_tokens: int = 4096) -> str:
    """Call the optional DeepSeek adapter (key stays inside the adapter/secret boundary)."""
    adapter = provider_adapters.deepseek_adapter()
    try:
        result = adapter.generate(prompt, model_id, max_tokens)
    except MablopError:
        usage_meter.record_provider_call("deepseek", model_id, failed=True)
        raise
    usage_meter.record_provider_call(
        "deepseek", model_id, input_tokens=result.input_tokens, output_tokens=result.output_tokens
    )
    return result.text


def provider_available(name: str) -> bool:
    """Whether a provider can be used right now (never exposes a key)."""
    if name == "bedrock":
        return True
    if name == "gemini":
        if _active_gemini_transport() is None or not gemini_key_store.get_active_secret():
            return False
        return bool(gemini_policy.gemini_draft_policy()["budget"].get("available", True))
    if name == "deepseek":
        return provider_adapters.deepseek_adapter().available()
    if name == "own":
        import user_provider_keys

        return user_provider_keys.active() is not None
    return False


def _estimate_tokens(prompt: str) -> int:
    """Rough input-token estimate (4 chars per token) used only for the per-call cap."""
    return max(1, len(prompt or "") // 4)


def _provider_model(provider: str, tier: str = TIER_QUALITY) -> str:
    if provider == "gemini":
        return gemini_policy.draft_model()
    if provider == "deepseek":
        return provider_policy.load_policy().record("deepseek").model
    if provider == "own":
        import user_provider_keys

        selected = user_provider_keys.active()
        return selected["model"] if selected else "own"
    return _model_for_tier(tier)


# Provider text already received by the streaming adapter (ai-draft-development-chatbot 3.3).
# While set, generate_from_prompt skips the provider call and normalizes/saves this text, so the
# streamed result and the saved Markdown share one code path.
_prestreamed_text: contextvars.ContextVar = contextvars.ContextVar("prestreamed_text", default=None)


@contextlib.contextmanager
def prestreamed_text(text: str):
    """Use `text` as the provider output for generate_from_prompt inside the block."""
    token = _prestreamed_text.set(text)
    try:
        yield
    finally:
        _prestreamed_text.reset(token)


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
    model_id = _provider_model(provider, tier)
    if _prestreamed_text.get() is None and provider != "own":  # own key: the member's account limits apply
        # Per-call token cap and quotas are checked with the real prompt size before any call (Req 8.4).
        reason = usage_meter.check_provider_quota(provider, model_id, estimated_tokens=_estimate_tokens(prompt))
        if reason:
            raise MablopError("quota_exceeded", f"{provider} draft quota is exhausted ({reason})",
                              retryable=provider_policy.BLOCK_REASONS.get(reason, False), reason=reason)
    if _prestreamed_text.get() is not None:  # streaming adapter already received the text (task 3.3)
        raw = _prestreamed_text.get()
    elif provider == "bedrock":
        with usage_meter.feature_scope("draft"):
            raw = bedrock.text_generate(prompt, model_id)
    elif provider == "deepseek":
        raw = deepseek_generate(prompt, model_id)
    elif provider == "own":
        import user_provider_keys

        raw = user_provider_keys.generate(prompt)["text"]
    else:
        raw = gemini_generate(prompt, model_id)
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
    if provider != "bedrock":
        cost = {"status": "user-paid"} if provider == "own" else {"status": usage_meter.cost_status(model_id)}
        result.update({"provider": provider, "model": model_id, "cache": {"hit": False}, "cost": cost})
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


def normalize_research_run_ids(value) -> list:
    """Validate a run-id selection: strings only, max 20, first-occurrence order, deduped.

    None or an empty list means no selection. Anything else invalid is bad_request.
    """
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > _MAX_RESEARCH_IDS:
        raise MablopError("bad_request", f"run id selection must be a list of at most {_MAX_RESEARCH_IDS} ids")
    out = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise MablopError("bad_request", "run id selection must contain non-empty strings")
        if item not in out:
            out.append(item)
    return out


def _exclusion(run_id, reason, retryable) -> dict:
    return {"runId": run_id, "reason": reason, "retryable": retryable}


def resolve_materials(research_run_ids, owner_id) -> dict:
    """Resolve selected runs into prompt material for the acting user only.

    Ownership is checked solely through the Session_Token user prefix (owner_id is
    the token's userId). Missing, foreign or unreadable runs are recorded in
    excludedResearchRuns instead of failing the request. Only summaries of usable
    runs and succeeded Info_Sources reach the result; failed/skipped sources and
    failed runs are left out, and a sourceId shared by several runs appears once.
    """
    import research_store

    ids = normalize_research_run_ids(research_run_ids)
    runs, sources, excluded, summaries = [], [], [], []
    seen_sources = set()
    total = 0
    with user_scope.bind(owner_id):
        for run_id in ids:
            try:
                material = research_store.read_run_material(run_id)
            except MablopError as err:
                if err.code == "not_found":
                    excluded.append(_exclusion(run_id, "not_found", False))
                else:
                    excluded.append(_exclusion(run_id, "unreadable", True))
                continue
            except Exception:
                excluded.append(_exclusion(run_id, "unreadable", True))
                continue
            run = material["run"]
            if run.get("status") == "failed":
                excluded.append(_exclusion(run_id, "failed", True))
                continue
            good = [s for s in material["sources"] if s.get("status") == "succeeded"]
            if not good:
                excluded.append(_exclusion(run_id, "no_sources", True))
                continue
            runs.append({"runId": run_id, "status": run.get("status")})
            if material["summary"] is not None:
                summaries.append(material["summary"])
            for src in good:
                sid = src.get("sourceId")
                if sid in seen_sources:
                    continue
                seen_sources.add(sid)
                excerpt = str(src.get("excerpt") or "")[:_MAX_EXCERPT_CHARS]
                excerpt = excerpt[: max(0, _MAX_RESEARCH_CHARS - total)]
                total += len(excerpt)
                sources.append({
                    "sourceId": sid, "runId": run_id, "title": src.get("title"),
                    "domain": src.get("domain"), "url": src.get("url"),
                    "sourceLabel": src.get("sourceLabel") or "fact", "excerpt": excerpt,
                })
    return {
        "runs": runs,
        "sources": sources,
        "excludedResearchRuns": excluded,
        "summary": {"summaries": summaries},
    }


def _safe_url(url):
    """Only plain http(s) URLs may be shown as a source link; anything else becomes None."""
    if not isinstance(url, str):
        return None
    value = url.strip()
    if not re.match(r"^https?://[^\s<>\"']+$", value, re.IGNORECASE):
        return None
    return value


def _dedupe_sources(sources) -> list:
    """First occurrence of each sourceId wins; entries without an id are dropped."""
    seen, out = set(), []
    for src in sources or []:
        sid = src.get("sourceId") if isinstance(src, dict) else None
        if not sid or sid in seen:
            continue
        seen.add(sid)
        out.append(src)
    return out


def materials_to_context(materials: dict):
    """Turn resolve_materials() output into the research context used by prompt and provenance.

    Only deduped sources labelled `fact` that carry an excerpt are kept, which is exactly the
    set the prompt renders, so prompt and provenance cannot disagree. Facts that cite a source
    outside that set lose those ids (and become `unverified` in provenance). Returns None when
    no source remains, so no provenance is written and no source count exists.
    """
    sources = []
    for src in _dedupe_sources((materials or {}).get("sources")):
        if (src.get("sourceLabel") or "fact") != "fact" or not src.get("excerpt"):
            continue
        sources.append({**src, "url": _safe_url(src.get("url"))})
    if not sources:
        return None
    used = {s["sourceId"] for s in sources}
    facts, interpretation, unverified = [], [], []
    for summary in ((materials or {}).get("summary") or {}).get("summaries") or []:
        if not isinstance(summary, dict):
            continue
        for item in summary.get("facts") or []:
            if isinstance(item, dict):
                ids = [i for i in item.get("sourceIds") or [] if i in used]
                facts.append({**item, "sourceIds": ids})
            elif item:
                facts.append({"text": str(item), "sourceIds": []})
        interpretation.extend(summary.get("generatedInterpretation") or [])
        unverified.extend(summary.get("unverified") or [])
    run_ids = [s["runId"] for s in sources]
    run_ids = list(dict.fromkeys(run_ids))
    return {
        "summary": {"facts": facts, "generatedInterpretation": interpretation, "unverified": unverified},
        "sources": sources, "voc": [], "runId": None, "runStatus": None, "runIds": run_ids,
    }


def _merge_contexts(primary, secondary):
    """Combine the multi-run context with the legacy one; primary sources win on duplicate ids."""
    if primary is None:
        return secondary
    if secondary is None:
        return primary
    merged = dict(primary)
    merged["sources"] = _dedupe_sources(list(primary["sources"]) + list(secondary["sources"]))
    merged["voc"] = list(primary["voc"]) + list(secondary["voc"])
    return merged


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
    sources = [
        s for s in _dedupe_sources(ctx.get("sources"))
        if (s.get("sourceLabel") or "fact") == "fact"  # generated/unverified/user-input are never links
    ]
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
            {**{k: s.get(k) for k in ("sourceId", "title", "domain", "url", "sourceLabel")},
             "url": _safe_url(s.get("url"))}
            for s in sources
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


# Removed inputs (ai-draft-development-chatbot 3.3, 3.6): pasted material and the single run id
# are rejected explicitly so they can never become hidden user-input provenance.
_DEPRECATED_MATERIAL_FIELDS = {
    "materialText": "materialText is no longer supported; select research runs with researchRunIds",
    "researchRunId": "researchRunId is no longer supported; send researchRunIds",
}


def _reject_deprecated_material(payload: dict) -> None:
    for field, message in _DEPRECATED_MATERIAL_FIELDS.items():
        if field in payload:
            raise MablopError("bad_request", message)


def provider_block_reason(name: str) -> str | None:
    """Why `name` cannot be called right now (unavailable or quota), or None when it can."""
    if not provider_available(name):
        if name == "gemini" and _active_gemini_transport() is not None and gemini_key_store.get_active_secret():
            return gemini_policy.gemini_draft_policy()["budget"].get("reason") or "provider_unavailable"
        return "provider_unavailable"
    if name in ("gemini", "own"):
        return None  # Gemini quota applied above; an own key has only the member's account limits
    return usage_meter.check_provider_quota(name, _provider_model(name))


def provider_stream_support(name: str) -> bool:
    """Whether the provider can stream per Provider_Policy (a flag only; no key or prompt)."""
    try:
        return bool(provider_policy.load_policy().record(name).stream)
    except Exception:  # noqa: BLE001
        return False


def _run_provider_chain(primary: str, attempt, *, bedrock_fallback: bool, failure_fallback: bool,
                        policy=None):
    """Try `primary`, then only the Provider_Policy providers after it, each at most once.

    A provider blocked by quota/cost caps or unavailable is skipped without being called. A
    provider *call* failure moves on only when `failure_fallback` is set; otherwise the original
    error is raised. Bedrock is used as a fallback only when `bedrock_fallback` (server-side
    authorization). When nothing could serve the request, a single standard error with
    `retryable` and a policy reason is raised; there is no retry loop (Req 8.4, 8.5).
    Returns (result, provider_used, attempts).
    """
    policy = policy or provider_policy.load_policy()
    # The member's own key never falls back to a service-paid provider.
    chain = [primary] if primary == "own" else [primary] + [n for n in policy.next_providers(primary) if n != primary]
    attempts = []
    last_error = None
    for index, name in enumerate(chain):
        if index > 0 and name == "bedrock" and not bedrock_fallback:
            attempts.append({"provider": name, "reason": "fallback_not_authorized"})
            continue
        reason = provider_block_reason(name)
        if reason:
            attempts.append({"provider": name, "reason": reason})
            continue
        try:
            return attempt(name), name, attempts
        except MablopError as err:
            if err.code == "quota_exceeded":  # blocked before the provider call (cap or lite quota)
                attempts.append({"provider": name, "reason": err.reason or "quota_exceeded"})
                last_error = err
                continue
            if not failure_fallback:
                raise
            attempts.append({"provider": name, "reason": "provider_failed"})
            last_error = err
        except Exception as err:  # noqa: BLE001 - provider transport/SDK error
            if not failure_fallback:
                raise
            attempts.append({"provider": name, "reason": "provider_failed"})
            last_error = err
    if len(attempts) == 1 and last_error is not None:
        raise last_error  # a single blocked/failed provider keeps its own error (e.g. lite quota)
    raise provider_policy.blocked_error(attempts)


def generate_draft(payload: dict, tier: str = TIER_QUALITY, provider: str | None = None,
                   *, bedrock_fallback: bool = False) -> dict:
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
    _reject_deprecated_material(payload)
    requested = provider if provider is not None else payload.get("draftProvider")
    if requested in (None, ""):
        # No explicit choice: Provider_Policy's cost-first default among usable providers (Req 8.3).
        provider = provider_policy.select_default_provider(provider_available)
    else:
        provider = gemini_policy.validate_draft_provider(requested)
    if provider == "own" and not provider_available("own"):
        raise MablopError("provider_unavailable", "마이페이지에서 내 API key를 먼저 등록해 주세요.")
    raw_keys = payload.get("imageKeys") or []
    # Only the acting user's own image keys are accepted; nothing is read before this check (Req 8.7).
    s3store.assert_own_image_keys(raw_keys)
    image_keys = raw_keys[:_MAX_IMAGES]

    # Optional research material: validated/owned before any Bedrock call; None => legacy flow.
    multi_ids = normalize_research_run_ids(payload.get("researchRunIds"))
    materials = resolve_materials(multi_ids, user_scope.current_user_id()) if multi_ids else None
    excluded = materials["excludedResearchRuns"] if materials is not None else []
    research_context = _merge_contexts(
        materials_to_context(materials),
        load_research_context(None, payload.get("infoSourceIds"), payload.get("vocIds")),
    )

    lite_state = {"remaining": None}

    def attempt(name):
        # A lite Bedrock draft takes its quota slot before the call; a failed generation gives it back.
        lite = tier == TIER_LITE and name == "bedrock"
        if lite:
            lite_state["remaining"] = usage_meter.reserve_lite_draft()
        try:
            return _generate_for_request(payload, image_keys, research_context, tier, name, excluded)
        except Exception:
            if lite:
                usage_meter.release_lite_draft()
                lite_state["remaining"] = None
            raise

    # Fallback after a failed call needs the request opt-in plus server policy; quota blocks
    # follow Provider_Policy automatically. Bedrock as a fallback needs server authorization.
    result, used, attempts = _run_provider_chain(
        provider, attempt,
        bedrock_fallback=bool(bedrock_fallback),
        failure_fallback=gemini_policy.fallback_allowed(payload.get("allowProviderFallback")),
    )
    if used != provider:
        result["providerFallback"] = {"from": provider, "to": used, "attempts": attempts}
    result["fallbackUsed"] = used != provider
    result["streamSupport"] = provider_stream_support(used)
    prov = result.get("provenance")
    if isinstance(prov, dict):  # same flags in the stored provenance; no key, prompt or error text
        prov["fallbackUsed"] = result["fallbackUsed"]
        prov["streamSupport"] = result["streamSupport"]
        if used != provider:
            prov["providerFallback"] = {"from": provider, "to": used,
                                        "reasons": [a.get("reason") for a in attempts]}
        s3store.put_json(_provenance_key(result["draftId"]), prov)
    remaining = lite_state["remaining"]
    result["tier"] = tier
    if materials is not None:
        result["excludedResearchRuns"] = excluded
        result.setdefault("researchRunIds", [])
    if remaining is not None:
        result["liteRemaining"] = remaining
    return result


def _generate_for_request(payload: dict, image_keys: list, research_context, tier: str, provider: str = "bedrock", excluded=None) -> dict:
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
            cache=result.get("cache"),
            cost=result.get("cost") or {"status": usage_meter.cost_status(result.get("model") or _provider_model(provider, tier))},
        )
        if research_context.get("runIds"):
            provenance["researchRunIds"] = list(research_context["runIds"])
            result["researchRunIds"] = list(research_context["runIds"])
        if excluded:
            provenance["excludedResearchRuns"] = list(excluded)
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
