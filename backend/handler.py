"""Single Lambda handler (Req 8.1): Access_Controller then dispatch on `action`.

YAGNI: one function, a plain dict dispatch table, stdlib json/base64. No
framework, no middleware. Access control runs first (Req 5.2); any failure
returns the common error shape (Req 6.2 keeps Bedrock behind the Lambda, so
nothing leaks). Unknown action -> 400 bad_request (Req 8.1, 8.5).
"""
import base64
import json

import access_controller
import auth_log
import auth_messages
import auth_service
import contracts
import draft_history
import activity_store
import admin_usage
import auth_store
import chat_service
import user_provider_keys
import drafting_engine
import errors
import grant_service
import gemini_key_store
import gemini_policy
import image_analyzer
import research
import research_providers
import research_store
import crawler
import style_learner
import usage_meter
import user_scope
import voc_store
from errors import MablopError


def _record_research_provider_usage(provider_results, *, cache_hit: bool = False):
    """Meter one bounded call per provider/model without storing research text."""
    seen = set()
    for result in provider_results or []:
        if not isinstance(result, dict):
            continue
        provenance = result.get("provenance") or {}
        provider = result.get("provider") or provenance.get("provider")
        if not provider:
            continue
        model = result.get("model") or provenance.get("model") or "unknown"
        key = (provider, model)
        if key in seen:
            continue
        seen.add(key)
        failed = result.get("status") in {"failed", "skipped"}
        usage_meter.record_research({}, cache_hit, provider=provider, model=model, failed=failed)


# action -> component callable taking (body, ctx). Component bodies land in tasks 5-9;
# stubs raise NotImplementedError, which the outer guard turns into a clean 500.
FEATURE_ACTIONS = contracts.NEW_ACTIONS
DISPATCH = {
    "issue-presigned-urls": lambda body, ctx: image_analyzer.issue_presigned_urls(body.get("files", [])),
    "learn-style": lambda body, ctx: style_learner.learn_style(body),
    "analyze-images": lambda body, ctx: image_analyzer.analyze_images(body.get("images", [])),
    "generate-draft": lambda body, ctx: _generate_draft(body, ctx),
    "get-result": lambda body, ctx: _get_result(body),
    "get-learning-status": lambda body, ctx: style_learner.get_learning_status(),
    "preview-learning-sources": lambda body, ctx: style_learner.preview_learning_sources(body),
    "rebuild-from-stored": lambda body, ctx: style_learner.rebuild_from_stored(),
    # Account actions (user-auth-admin Req 17.4). No refresh action exists.
    "login": auth_service.login,
    "register": auth_service.register,
    "bootstrap-admin": auth_service.bootstrap_admin,
    "get-me": auth_service.get_me,
    "change-password": auth_service.change_password,
    "migrate-legacy-data": auth_service.migrate_legacy_data,
    "admin-list-users": auth_service.admin_list_users,
    "admin-approve-user": auth_service.admin_approve_user,
    "admin-reject-user": auth_service.admin_reject_user,
    "admin-disable-user": auth_service.admin_disable_user,
    "admin-enable-user": auth_service.admin_enable_user,
    "admin-delete-user": auth_service.admin_delete_user,
    "admin-reset-password": auth_service.admin_reset_password,
    # Bedrock usage Grants
    "grant-request": grant_service.request,
    "grant-list-mine": grant_service.list_mine,
    "admin-grant-list": grant_service.admin_list,
    "admin-grant-approve": grant_service.admin_approve,
    "admin-grant-reject": grant_service.admin_reject,
    "admin-grant-revoke": grant_service.admin_revoke,
    # Draft history
    "list-drafts": draft_history.list_drafts,
    "delete-draft": draft_history.delete_draft,
    "get-usage": usage_meter.get_usage,
    "get-learning-post": lambda body, ctx: style_learner.get_learning_post(body),
    "rename-learning-post": lambda body, ctx: style_learner.rename_learning_post(body),
    # VOC / administrator operations
    "create-voc": lambda body, ctx: _create_voc(body, ctx),
    "list-voc": lambda body, ctx: voc_store.list_voc(status=body.get("status"), limit=body.get("limit", 100), cursor=body.get("cursor")),
    "get-voc": lambda body, ctx: {"voc": voc_store.get_voc(body.get("vocId"))},
    "update-voc": lambda body, ctx: {"voc": voc_store.update_voc(body.get("vocId"), category=body.get("category"), title=body.get("title"), body=body.get("body"))},
    "archive-voc": lambda body, ctx: {"voc": voc_store.archive_voc(body.get("vocId"))},
    "admin-list-voc": lambda body, ctx: {
        **voc_store.admin_list_voc(user_id=body.get("userId"), status=body.get("status"),
                                   from_date=body.get("from"), to_date=body.get("to"),
                                   limit=body.get("limit", 100), cursor=body.get("cursor")),
        "accessScope": {"kind": "admin", "requestedBy": ctx.user_id, "userId": body.get("userId")},
    },
    "admin-update-voc-status": lambda body, ctx: {"voc": voc_store.admin_update_voc_status(
        body.get("userId"), body.get("vocId"), body.get("status"), actor_id=ctx.user_id
    )},
    "admin-reply": lambda body, ctx: {"voc": voc_store.admin_reply_voc(
        body.get("ownerId"), body.get("vocId"), body.get("body"),
        actor_login_id=(ctx.user or {}).get("loginId"),
    )},
    "admin-get-voc": lambda body, ctx: {"voc": voc_store.admin_get_voc(body.get("ownerId"), body.get("vocId"))},
    # Gemini key administration. The helper validates and forwards the secret
    # directly to the secret-store boundary; it never returns the request value.
    "admin-gemini-key-status": lambda body, ctx: _gemini_key_action(body, ctx),
    "admin-gemini-key-register": lambda body, ctx: _gemini_key_action(body, ctx),
    "admin-gemini-key-rotate": lambda body, ctx: _gemini_key_action(body, ctx),
    "admin-gemini-key-disable": lambda body, ctx: _gemini_key_action(body, ctx),
    # The endpoint is still protected by access_controller.ADMIN_ONLY_ACTIONS;
    # user records are obtained from the server-side account index.
    "admin-cost-summary": lambda body, ctx: _admin_cost_summary(body, ctx),
    "get-activity": lambda body, ctx: activity_store.get_activity(body, ctx),
    # Research actions execute only inside the verified user scope. The browser
    # reaches these through postJson; S3 and the collector remain server-side.
    "run-research": lambda body, ctx: _run_research(body),
    "get-research-run": lambda body, ctx: _get_research_run(body),
    "list-research-runs": lambda body, ctx: _list_research_runs(body),
}

# Draft_Session chat actions (ai-draft-development-chatbot task 4.1).
DISPATCH.update(chat_service.ACTIONS)
# Members' own AI API keys ("내 API key").
DISPATCH.update(user_provider_keys.ACTIONS)

# The twenty actions added by user-auth-admin: an unexpected exception there is
# reported with a generic message only (Req 6.6, 22.11).
AUTH_SCOPE_ACTIONS = frozenset(
    {
        "login",
        "register",
        "bootstrap-admin",
        "get-me",
        "change-password",
        "migrate-legacy-data",
        "admin-list-users",
        "admin-approve-user",
        "admin-reject-user",
        "admin-disable-user",
        "admin-enable-user",
        "admin-delete-user",
        "admin-reset-password",
        "grant-request",
        "grant-list-mine",
        "admin-grant-list",
        "admin-grant-approve",
        "admin-grant-reject",
        "admin-grant-revoke",
        "list-drafts",
        "delete-draft",
        "get-usage",
        "get-learning-post",
        "rename-learning-post",
        "run-research",
        "get-research-run",
        "list-research-runs",
        "create-voc",
        "list-voc",
        "get-voc",
        "update-voc",
        "archive-voc",
        "admin-list-voc",
        "admin-update-voc-status",
        "admin-reply",
        "admin-get-voc",
        "admin-gemini-key-status",
        "admin-gemini-key-register",
        "admin-gemini-key-rotate",
        "admin-gemini-key-disable",
        "admin-cost-summary",
        "get-activity",
    }
)


AUTH_SCOPE_ACTIONS = AUTH_SCOPE_ACTIONS | chat_service.CHAT_ACTIONS | contracts.USER_KEY_ACTIONS


def _research_fetch(url: str) -> str:
    """Fetch and reduce one public source on the backend only."""
    return crawler.extract_body(crawler.crawl(url))


def _research_model() -> str:
    # Low-cost Claude Haiku 4.5 (env MABLOP_LITE_MODEL), same id the lite tier uses.
    return drafting_engine._lite_model()


def _generate_draft(body: dict, ctx) -> dict:
    """Select a draft provider after authorization; secrets enter only provider code."""
    provider = gemini_policy.validate_draft_provider(body.get("draftProvider"))
    request = dict(body)
    request["draftProvider"] = provider
    # Fallback may use Bedrock only after the approved-account authorization (no Grant gate).
    # Passed as an argument from the verified ctx, never read from the request body.
    bedrock_fallback = ctx.role == "admin" or ctx.tier == drafting_engine.TIER_QUALITY
    if provider == "bedrock":
        return drafting_engine.generate_draft(body, tier=ctx.tier, bedrock_fallback=bedrock_fallback)
    return drafting_engine.generate_draft(request, tier=ctx.tier, provider=provider,
                                          bedrock_fallback=bedrock_fallback)


def _admin_cost_summary(body: dict, ctx) -> dict:
    """Return all-user monthly usage for a verified administrator only."""
    # Deliberately do not pass body.get("userId"): the account index is the
    # source of truth and access_controller has already verified admin role.
    return admin_usage.admin_cost_summary(body.get("month"), auth_store.list_users())


def _reserved_admin_action(body: dict, ctx) -> dict:
    """Retained for compatibility with callers importing the old helper."""
    raise MablopError("bad_request", "admin action is not available yet")


def _gemini_key_action(body: dict, ctx) -> dict:
    """Execute an administrator key action using only verified context identity."""
    action = body.get("action")
    gemini_policy.validate_action_payload(action, body)
    if action == "admin-gemini-key-status":
        return gemini_key_store.status()
    if action == "admin-gemini-key-disable":
        return gemini_key_store.disable(ctx.user_id)
    secret = body.get("apiKey", body.get("key"))
    if action == "admin-gemini-key-register":
        return gemini_key_store.register(secret, ctx.user_id)
    if action == "admin-gemini-key-rotate":
        return gemini_key_store.rotate(secret, ctx.user_id)
    raise MablopError("bad_request", "unknown Gemini key action")


def _create_voc(body: dict, ctx) -> dict:
    # The administrator is the inquiry recipient, so that account cannot post.
    if ctx.role == "admin":
        raise MablopError("forbidden", "관리자 계정은 의견을 등록할 수 없습니다.")
    return {"voc": voc_store.create_voc(body.get("category"), body.get("title"), body.get("body"))}


def _collect_ai_overview(keyword: str):
    """Google AI Overview for the keyword as one 'google-ai-overview' source (SerpApi, 23.1).

    Returns (source or None, controls). A missing key, a query without an overview, or a failed
    request each add one control; none of them fails the run.
    """
    import urllib.parse

    import serp_ai_overview
    from contracts import iso_ms

    try:
        overview, control = serp_ai_overview.fetch_ai_overview(keyword)
    except Exception:  # noqa: BLE001 - the reason stays private; the run continues without it
        return None, ["serp_request_failed"]
    if overview is None:
        return None, [control]
    url = "https://www.google.com/search?q=" + urllib.parse.quote(keyword)
    source = {
        "sourceId": "ai_overview",
        "source": "ai_overview",
        "sourceType": "google-ai-overview",
        "query": keyword,
        "url": url,
        "normalizedUrl": url,
        "title": f"구글 AI 개요: {keyword}",
        "collectedAt": iso_ms(),
        "status": "succeeded",
        "excerpt": overview["text"],
        "errorCode": None,
        "errorMessage": None,
    }
    return source, []

def _run_research(body: dict) -> dict:
    """Collect the required primary links and persist the basic run contract."""
    from contracts import iso_ms, new_id
    from contracts.research import classify_research_request

    contract = classify_research_request(body)
    contract_type = contract["contractType"]
    keyword = body.get("keyword")
    if not isinstance(keyword, str) or not 1 <= len(keyword.strip()) <= research.MAX_KEYWORD_CHARS:
        raise MablopError("validation_error", "keyword must be a string of 1 to 80 characters")
    keyword = keyword.strip()
    links = contract["links"]
    if contract_type == "keyword-research":
        # sourceType belongs to VOC records and is intentionally ignored here.
        links = []
    # The keyword drives one Brave web search; any legacy `search` field is ignored.
    search_setting = {"enabled": True, "queries": [keyword]}
    progress = research.ProgressTracker()
    progress.advance("preparing")
    try:
        budget = body.get("budget") if isinstance(body.get("budget"), dict) else {}
        max_search_calls = budget.get("maxSearchCalls", 1)
        research.validate_primary_links(links)  # cardinality/URL errors before any cache or fetch work
        summary_settings = body.get("summary") if isinstance(body.get("summary"), dict) else {}
        cache_key = research.build_cache_key(
            links, {**summary_settings, "search": search_setting}, budget, keyword=keyword,
            provider_plan=body.get("providerPlan") or summary_settings.get("providerPlan"),
        )
        cached = research.lookup_cache(cache_key, research_store.get_cache)
        if cached is not None:
            try:
                run = research_store.get_research_run(cached["runId"])
                summary = research_store.get_research_summary(run["summaryId"])
            except MablopError:
                run = None
            if run is not None:
                usage = research.merge_research_usage(run.get("usage"), cache_hit=True)
                usage_meter.record_research(usage, True)
                _record_research_provider_usage(run.get("providerResults"), cache_hit=True)
                return {
                    "contractType": run.get("contractType", contract_type),
                    "runId": run["runId"],
                    "status": run["status"],
                    "summary": summary,
                    "sources": research_store.list_info_sources(run["runId"]),
                    "usage": usage,
                    "budget": body.get("budget") or {},
                    "cacheHit": True,
                    "cacheExpiresAt": cached["expiresAt"],
                    "controls": run.get("controls", []),
                    "providerPlan": run.get("providerPlan"),
                    "providerResults": run.get("providerResults", []),
                    "partial": run.get("partial", run.get("status") == "partial"),
                    "retryable": run.get("retryable", False),
                    "costControl": run.get("costControl", {}),
                    "keyword": run.get("keyword", keyword),
                }
        run_id = new_id("run")
        if contract_type == "keyword-research":
            # Keyword runs use exactly one provider plan.  This replaces the
            # legacy Brave call plus the separate SerpApi overview call, so a
            # provider cannot be invoked twice for the same query.
            configured_plan = summary_settings.get("providerPlan") or body.get("providerPlan")
            default_brave = research.default_search_provider()
            if configured_plan is None:
                plan_entries = []
                if default_brave is not None:
                    plan_entries.append({"name": "brave", "role": "web-search"})
                plan_entries.append({"name": "serpapi", "role": "google-ai-overview"})
                configured_plan = plan_entries
            plan = research_providers.ProviderPlan.from_mapping(configured_plan)
            adapters = {}
            for spec in plan.enabled():
                if spec.name == "brave":
                    adapters[spec.name] = research_providers.BraveAdapter(default_brave)
                elif spec.name == "serpapi":
                    adapters[spec.name] = research_providers.SerpApiAdapter(overview=spec.role == "google-ai-overview")
                else:
                    adapter_type = research_providers.ADAPTER_TYPES[spec.name]
                    adapters[spec.name] = adapter_type()
            evaluator = research.CostBudgetEvaluator(budget)
            progress.advance("searching")
            provider_key = cache_key
            provider_sources, provider_controls = research_providers.execute_provider_plan(
                keyword, run_id, plan, adapters, evaluator=evaluator, budget=budget,
                cache_key=None,
            )
            progress.advance("collecting_sources")
            # Preserve the existing bounded enrichment behavior for web results.
            enriched = 0
            for source in provider_sources:
                if enriched >= 3 or source.get("status") != "succeeded" or not source.get("normalizedUrl"):
                    continue
                if not evaluator.start(requests=1, input_chars=2000):
                    break
                try:
                    text = research._excerpt(_research_fetch(source["normalizedUrl"]), 2000)
                except Exception:
                    text = ""
                if text:
                    source["excerpt"] = text
                enriched += 1
            for control in evaluator.controls:
                if control not in provider_controls:
                    provider_controls.append(control)
            provider_sources = [
                source for source in provider_sources
                if not (source.get("status") == "succeeded" and "naver.com" in str(source.get("url") or source.get("providerReference") or "").lower())
            ]
            # Preserve the legacy diagnostic alongside the normalized provider code.
            if any(source.get("errorMessage") == "ai_overview_unavailable" for source in provider_sources):
                provider_controls.append("ai_overview_unavailable")
            if default_brave is None and "search_provider_unavailable" not in provider_controls:
                provider_controls.append("search_provider_unavailable")
            successful = any(source.get("status") == "succeeded" for source in provider_sources)
            failed = any(source.get("status") in {"failed", "skipped"} for source in provider_sources)
            budget_control = any(control.endswith("_reached") for control in provider_controls)
            collected = {
                "status": "partial" if successful and (failed or budget_control) else ("completed" if successful else ("budget-exhausted" if budget_control else "failed")),
                "sources": provider_sources,
                "summary": {"omitted": None},
                "searchCalls": evaluator.usage.get("searchCalls", 0),
                "usage": evaluator.usage,
                "controls": provider_controls,
                "providerPlan": plan.as_dict(),
                "providerResults": [
                    {"provider": source.get("provider"), "sourceId": source.get("sourceId"),
                     "status": source.get("status"), "errorCode": source.get("errorCode"),
                     "retryable": source.get("retryable", False),
                     "provenance": source.get("provenance", {})}
                    for source in provider_sources
                ],
                "providerCacheKey": provider_key,
            }
        else:
            collected = research.run_research(
                links,
                _research_fetch,
                search=search_setting,
                search_provider=research.default_search_provider(),
                max_search_calls=max_search_calls,
                budget=budget,
                enrich_top=3,
                progress=progress,
            )
    except (research.ResearchValidationError, research.URLValidationError, ValueError) as exc:
        raise MablopError("validation_error", str(exc)) from exc

    if contract_type != "keyword-research":
        overview_source, overview_controls = _collect_ai_overview(keyword)
        collected = {**collected, "sources": list(collected["sources"]) + ([overview_source] if overview_source else []), "controls": list(collected["controls"]) + overview_controls}

    summary_id = new_id("summary")
    sources = []
    remapped = []
    primary_ids = []
    search_ids = []
    for item in collected["sources"]:
        source_id = new_id("src")
        source = dict(item)
        source["sourceId"] = source_id
        source["runId"] = run_id
        source["title"] = source.get("title") or source.get("normalizedUrl") or source.get("query") or "검색 결과"
        normalized_url = source.get("normalizedUrl")
        source["domain"] = normalized_url.split("/", 3)[2] if isinstance(normalized_url, str) else None
        source["sourceLabel"] = "fact"
        saved = research_store.save_info_source(source)
        sources.append(saved)
        remapped.append(source)
        if source.get("sourceType") in ("web-search", "google-ai-overview"):
            search_ids.append(source_id)
        else:
            primary_ids.append(source_id)

    # Provider diagnostics are additive, but source references must use the
    # persisted IDs after remapping.
    if collected.get("providerResults"):
        id_map = {old.get("sourceId"): new.get("sourceId") for old, new in zip(collected["sources"], remapped)}
        collected["providerResults"] = [
            {**result, "sourceId": id_map.get(result.get("sourceId"), result.get("sourceId"))}
            for result in collected["providerResults"]
        ]

    # One budgeted summary call; skipped when no source was collected.
    evaluator = research.CostBudgetEvaluator(budget)
    for key, value in collected["usage"].items():
        evaluator.usage[key] = value
    evaluator.controls.extend(c for c in collected["controls"] if c.endswith("_reached"))
    import bedrock

    progress.advance("summarizing")
    summarized, info = research.summarize_sources(
        remapped,
        lambda prompt, tokens: bedrock.text_generate(prompt, _research_model(), max_tokens=tokens),
        evaluator=evaluator,
        keyword=keyword,
        summary_schema="keyword-material-v1",
    )
    controls = list(collected["controls"])
    controls.extend(c for c in info["controls"] if c not in controls)
    has_success = any(s["status"] == "succeeded" for s in remapped)
    summary_ok = not (has_success and summarized["partial"])
    partial = collected["status"] == "partial" or not summary_ok
    omitted = summarized["omitted"] if not summary_ok else collected["summary"].get("omitted")
    run_status = "partial" if partial and collected["status"] == "completed" else collected["status"]
    summary = {
        "summaryId": summary_id,
        "runId": run_id,
        "keyword": keyword,
        "summarySchema": info.get("summarySchema", "keyword-material-v1"),
        "overview": summarized.get("overview", ""),
        "sections": summarized.get("sections", []),
        "titleIdeas": summarized.get("titleIdeas", []),
        "keywords": summarized.get("keywords", []),
        "facts": summarized["facts"],
        "generatedInterpretation": summarized["generatedInterpretation"],
        "unverified": summarized["unverified"],
        "sourceIds": [source["sourceId"] for source in sources if source["status"] == "succeeded"],
        "partial": partial,
        "omitted": omitted,
    }
    progress.advance("saving")
    progress.finish(run_status)
    run = {
        "runId": run_id,
        "contractType": contract_type,
        "status": run_status,
        **progress.fields(),
        "keyword": keyword,
        "overview": (summarized.get("overview") or "")[:120],
        "primarySourceIds": primary_ids,
        "searchSourceIds": search_ids,
        "summaryId": summary_id,
        "requestedAt": iso_ms(),
        "completedAt": iso_ms(),
        "usage": research.merge_research_usage(
            {
                "requests": collected["usage"].get("requests", 0) + (1 if info["called"] else 0),
                "inputChars": collected["usage"].get("inputChars", 0) + info["inputChars"],
                "outputTokens": info["outputTokens"],
                "searchCalls": collected["searchCalls"],
            }, cache_hit=False,
        ),
        "controls": controls,
        "providerPlan": collected.get("providerPlan"),
        "providerResults": collected.get("providerResults", []),
        "partial": partial,
        "retryable": any(source.get("retryable") for source in remapped if source.get("status") != "succeeded"),
        "costControl": {
            "budget": collected.get("budget", budget),
            "usage": collected.get("usage", {}),
            "controls": [control for control in controls if control.endswith("_reached") or control.startswith("provider")],
        },
    }
    cache_expires_at = None
    if collected["status"] == "completed" and summary_ok:
        entry = research.build_cache_entry(
            cache_key, run_id,
            {source["normalizedUrl"]: research.source_fingerprint(source.get("excerpt"))
             for source in sources if source.get("status") == "succeeded" and source.get("normalizedUrl")},
        )
        cache_expires_at = entry["expiresAt"]
        run["cacheKey"] = cache_key
        run["cacheExpiresAt"] = cache_expires_at
    saved_bundle = research_store.save_research_bundle(sources, summary, run)
    saved_summary = saved_bundle["summary"]
    saved_run = saved_bundle["run"]
    if cache_expires_at is not None:
        research_store.save_cache(cache_key, entry)
    usage_meter.record_research(saved_run["usage"], False)
    _record_research_provider_usage(saved_run.get("providerResults"), cache_hit=False)
    if saved_run["status"] != "failed":
        try:
            # Activity is best-effort: a failure here must never break the saved run.
            activity_store.record_event(
                "research-run", related_run_id=run_id, metadata={"status": saved_run["status"]}
            )
        except Exception:  # noqa: BLE001
            pass
    return {
        "runId": run_id,
        "contractType": contract_type,
        "status": saved_run["status"],
        "summary": saved_summary,
        "sources": sources,
        "usage": saved_run["usage"],
        "budget": body.get("budget") or {},
        "cacheHit": False,
        "cacheExpiresAt": cache_expires_at,
        "controls": saved_run["controls"],
        "providerPlan": saved_run.get("providerPlan"),
        "providerResults": saved_run.get("providerResults", []),
        "partial": saved_run.get("partial", partial),
        "retryable": saved_run.get("retryable", False),
        "costControl": saved_run.get("costControl", {}),
        "keyword": keyword,
        **progress.fields(),
    }


def _get_research_run(body: dict) -> dict:
    from contracts import validate_id

    run_id = validate_id(body.get("runId"), "run")
    run = research_store.get_research_run(run_id)
    summary = research_store.get_research_summary(run["summaryId"])
    return {"run": run, "summary": summary, "sources": research_store.list_info_sources(run_id)}


def _list_research_runs(body: dict) -> dict:
    from contracts import pagination

    page = pagination(body)
    return research_store.list_research_runs(limit=page["limit"], cursor=page["cursor"])


def _get_result(body: dict):
    """get-result routes by kind: draft -> Drafting_Engine retrieval, else Style_Learner.

    draft kind returns the stored Markdown for a draft id (task 9.8); other
    kinds fall through to the Style_Learner run-status retrieval (task 6.10).
    """
    kind = body.get("kind")
    if kind == "draft":
        return drafting_engine.get_result(body)
    return style_learner.learn_style(body)


def _raw_body(event: dict) -> str:
    """Decode the Function URL v2 body, honoring isBase64Encoded."""
    body = event.get("body")
    if body is None:
        return ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body).decode("utf-8")
    return body


def _generic_failure(err: Exception, event: str, user_id=None) -> dict:
    """internal_error with the generic message; only the exception class name is logged (Req 6.6)."""
    auth_log.log(event, f"error:{type(err).__name__}", user_id)
    return errors.error_response(MablopError("internal_error", auth_messages.INTERNAL))


def handler(event: dict, context=None) -> dict:
    """Authenticate, parse, look up the action, authorize by account approval and role, then dispatch in the user's scope."""
    event = event or {}
    headers = event.get("headers") or {}
    action = None
    user_id = None
    # Exceptions from these early stages always get the generic message.
    generic_stage = True
    try:
        raw = _raw_body(event)
        ctx = access_controller.check_request(headers, raw)
        user_id = ctx.user_id
        generic_stage = False
        body = json.loads(raw) if raw else {}
        if not isinstance(body, dict):
            raise MablopError("bad_request", "body must be a JSON object")
        action = body.get("action")
        fn = DISPATCH.get(action)
        if fn is None:
            raise MablopError("bad_request", f"unknown action: {action!r}")
        generic_stage = True  # Grant lookup is storage I/O; keep its failures generic.
        ctx = access_controller.authorize(ctx, body)  # approval/role authorization; no Grant gate
        generic_stage = False
        if ctx.user_id:
            with user_scope.bind(ctx.user_id):
                result = fn(body, ctx)
        else:
            result = fn(body, ctx)
        return errors.response(200, result)
    except MablopError as err:
        return errors.error_response(err)
    except Exception as err:  # noqa: BLE001 - no stack trace leaks to client
        if generic_stage or action in AUTH_SCOPE_ACTIONS:
            return _generic_failure(err, action if isinstance(action, str) else "request", user_id)
        return errors.error_response(err)
