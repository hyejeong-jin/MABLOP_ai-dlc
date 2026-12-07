// Central API client. Browser -> Lambda Function URL only. NO Bedrock SDK (Req 6.1).
// Base URL from env; the Session_Token is read from the stored login session and
// sent via the X-Mablop-Token header (Req 13.9).

import { clearSession, readSession } from "./auth/session";

const BASE_URL = import.meta.env.VITE_MABLOP_API_URL ?? "";
const TOKEN_HEADER = "X-Mablop-Token";

// Actions that are sent without a token. Mirrors the backend Auth_Exempt_Actions.
export const PUBLIC_ACTIONS: ReadonlySet<string> = new Set([
  "login",
  "register",
  "bootstrap-admin",
]);

export const SESSION_EXPIRED_MESSAGE = "로그인이 만료되었습니다. 다시 로그인하세요.";
export const NETWORK_ERROR_MESSAGE =
  "서버에 연결할 수 없습니다. 잠시 후 다시 시도하세요.";

// Common error shape from the backend: {"error": {"code","message"}}.
export interface ApiError {
  code: string;
  message: string;
}

export class ApiRequestError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiRequestError";
    this.status = status;
    this.code = code;
  }
}

// AuthProvider registers a callback that runs when an authenticated request gets 401.
let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(fn: (() => void) | null): void {
  unauthorizedHandler = fn;
}

function isPublicAction(body: Record<string, unknown>): boolean {
  return typeof body.action === "string" && PUBLIC_ACTIONS.has(body.action);
}

function fallbackMessage(status: number): string {
  return `요청을 처리하지 못했습니다. (HTTP ${status})`;
}

// POST JSON. The token comes from the stored session and is attached to every
// action except the public ones. The optional second parameter is the old token
// argument; it is ignored so call sites that still pass it keep compiling until
// they are migrated.
export async function postJson<TResponse>(
  body: Record<string, unknown>,
  _legacyToken?: string,
): Promise<TResponse> {
  const isPublic = isPublicAction(body);
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (!isPublic) {
    const session = readSession();
    if (session) headers[TOKEN_HEADER] = session.token;
  }

  let res: Response;
  try {
    res = await fetch(BASE_URL, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiRequestError(0, "network", NETWORK_ERROR_MESSAGE);
  }

  const data = (await res.json().catch(() => null)) as
    | { error?: ApiError }
    | TResponse
    | null;

  if (!res.ok) {
    if (res.status === 401 && !isPublic) {
      clearSession();
      try {
        unauthorizedHandler?.();
      } catch {
        // A failing callback must not hide the 401.
      }
      const err = (data as { error?: ApiError } | null)?.error;
      throw new ApiRequestError(401, err?.code ?? "unauthorized", SESSION_EXPIRED_MESSAGE);
    }
    const err = (data as { error?: ApiError } | null)?.error;
    throw new ApiRequestError(
      res.status,
      err?.code ?? "unknown",
      err?.message ?? fallbackMessage(res.status),
    );
  }

  return data as TResponse;
}

// --- Draft streaming client (task 3.3; Req 4.1-4.6, 12.1, 12.4) ---------------------------------
// A separate Function URL (VITE_MABLOP_STREAM_URL) serves stream-draft as NDJSON events. Streaming
// is used only when that URL exists AND its capability answer says streaming is on; otherwise, or
// when the endpoint cannot be reached before any event, the caller's synchronous request runs.
// The saved Markdown from the completed event always replaces the text assembled from deltas.
const STREAM_URL = import.meta.env.VITE_MABLOP_STREAM_URL ?? "";

export interface StreamCapabilities {
  streaming: boolean;
}

export type DraftStreamOutcome =
  | {
      kind: "completed";
      draft: DraftResponse;
      /** true when deltas were delivered progressively; false for a sync/replayed result */
      streamed: boolean;
      /** "completed_with_fallback": the stream broke but the saved result was delivered instead */
      status: "completed" | "completed_with_fallback";
    }
  | { kind: "interrupted"; retryable: boolean; reason: string; lastSeq: number };

export interface DraftStreamHandlers {
  onDelta?: (text: string, seq: number) => void;
}

let capabilityCache: Promise<StreamCapabilities> | null = null;

export function resetStreamCapabilities(): void {
  capabilityCache = null;
}

function streamHeaders(): Record<string, string> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const session = readSession();
  if (session) headers[TOKEN_HEADER] = session.token;
  return headers;
}

/** Ask the streaming endpoint what it supports. Any failure means "not supported". Cached per page. */
export function getStreamCapabilities(): Promise<StreamCapabilities> {
  if (!STREAM_URL) return Promise.resolve({ streaming: false });
  if (!capabilityCache) {
    capabilityCache = (async () => {
      try {
        const res = await fetch(STREAM_URL, {
          method: "POST",
          headers: streamHeaders(),
          body: JSON.stringify({ action: "stream-capabilities" }),
        });
        if (!res.ok) return { streaming: false };
        const data = (await res.json()) as { streaming?: boolean; protocol?: string };
        return { streaming: data.streaming === true && data.protocol === "ndjson-v1" };
      } catch {
        return { streaming: false };
      }
    })();
  }
  return capabilityCache;
}

export function newRequestId(): string {
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replace(/-/g, "")
      : Math.random().toString(36).slice(2) + Date.now().toString(36);
  return `req-${rand}`.slice(0, 64);
}

async function* readNdjson(res: Response): AsyncGenerator<Record<string, unknown>> {
  const emit = (line: string) => JSON.parse(line) as Record<string, unknown>;
  if (res.body && typeof res.body.getReader === "function") {
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let nl = buffer.indexOf("\n");
      while (nl >= 0) {
        const line = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 1);
        if (line) yield emit(line);
        nl = buffer.indexOf("\n");
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) yield emit(buffer.trim());
    return;
  }
  for (const line of (await res.text()).split("\n")) if (line.trim()) yield emit(line.trim());
}

const STREAM_UNAVAILABLE_STATUS = new Set([404, 405, 501, 503]);

async function postStream(body: Record<string, unknown>): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(STREAM_URL, { method: "POST", headers: streamHeaders(), body: JSON.stringify(body) });
  } catch {
    throw new ApiRequestError(0, "network", NETWORK_ERROR_MESSAGE);
  }
  if (res.ok) return res;
  const data = (await res.json().catch(() => null)) as { error?: ApiError } | null;
  if (res.status === 401) {
    clearSession();
    try {
      unauthorizedHandler?.();
    } catch {
      // A failing callback must not hide the 401.
    }
    throw new ApiRequestError(401, data?.error?.code ?? "unauthorized", SESSION_EXPIRED_MESSAGE);
  }
  throw new ApiRequestError(res.status, data?.error?.code ?? "unknown", data?.error?.message ?? fallbackMessage(res.status));
}

function toOutcome(event: Record<string, unknown>, streamed: boolean): DraftStreamOutcome | null {
  if (event.event === "draft.completed") {
    const result = event.result as DraftResponse;
    const status = event.status === "completed_with_fallback" ? "completed_with_fallback" : "completed";
    return { kind: "completed", draft: result, streamed: streamed && status === "completed", status };
  }
  if (event.event === "draft.interrupted") {
    return {
      kind: "interrupted",
      retryable: event.retryable !== false,
      reason: typeof event.reason === "string" ? event.reason : "stream_interrupted",
      lastSeq: typeof event.lastSeq === "number" ? event.lastSeq : 0,
    };
  }
  return null;
}

/**
 * Generate a draft, streaming when both sides support it and falling back to `sync` otherwise.
 * `body` is the generate-draft request (without `action`); `sync` performs the unchanged
 * synchronous generate-draft call. A repeated `requestId` re-delivers a saved result.
 */
export async function generateDraftStreaming(
  body: Record<string, unknown>,
  sync: () => Promise<DraftResponse>,
  handlers: DraftStreamHandlers = {},
  requestId: string = newRequestId(),
): Promise<DraftStreamOutcome> {
  const syncOutcome = async (): Promise<DraftStreamOutcome> => ({
    kind: "completed",
    draft: await sync(),
    streamed: false,
    status: "completed",
  });
  if (!(await getStreamCapabilities()).streaming) return syncOutcome();

  const request = { ...body, action: "stream-draft", requestId, stream: true };
  let res: Response;
  try {
    res = await postStream(request);
  } catch (err) {
    if (err instanceof ApiRequestError && (err.status === 0 || STREAM_UNAVAILABLE_STATUS.has(err.status))) {
      return syncOutcome(); // Function URL unavailable before any event: deterministic sync fallback
    }
    throw err;
  }

  let lastSeq = 0;
  try {
    for await (const event of readNdjson(res)) {
      if (event.event === "draft.delta" && typeof event.text === "string") {
        lastSeq = typeof event.seq === "number" ? event.seq : lastSeq + 1;
        handlers.onDelta?.(event.text, lastSeq);
        continue;
      }
      const outcome = toOutcome(event, true);
      if (outcome) return outcome;
    }
  } catch {
    // connection cut mid-stream: fall through to the saved-result lookup below
  }

  // The stream ended without a terminal event. Ask for the saved result of the same request id.
  try {
    const replay = await postStream(request);
    for await (const event of readNdjson(replay)) {
      const outcome = toOutcome(event, false);
      if (outcome?.kind === "completed") return { ...outcome, status: "completed_with_fallback", streamed: false };
      if (outcome) return outcome;
    }
  } catch {
    // no saved result reachable
  }
  return { kind: "interrupted", retryable: true, reason: "stream_cut", lastSeq };
}

// Shared action names and response contracts for user-owned feature APIs.
// The backend derives ownership from the verified Session_Token userId; any
// identity-like fields sent by a caller are ignored for authorization and keys.
export type VocAction =
  | "create-voc"
  | "list-voc"
  | "get-voc"
  | "update-voc"
  | "archive-voc"
  | "admin-list-voc"
  | "admin-reply"
  | "admin-get-voc"
  | "admin-update-voc-status";
export type ResearchAction = "run-research" | "get-research-run" | "list-research-runs";
export type ActivityAction = "get-activity";
export type FeatureAction = VocAction | ResearchAction | ActivityAction;

export interface FeatureActionRequest {
  action: FeatureAction;
  [field: string]: unknown;
}

export type SourceLabel = "fact" | "generated" | "user-input" | "unverified";
export type VocStatus = "new" | "reviewing" | "confirmed" | "archived";

export interface VocResponse {
  voc: Record<string, unknown>;
}

export interface VocListResponse {
  records: Array<Record<string, unknown>>;
  nextCursor?: string;
}

export interface ResearchResponse {
  runId: string;
  status: string;
  summary?: Record<string, unknown>;
  sources: Array<Record<string, unknown>>;
  usage: Record<string, unknown>;
  budget: Record<string, unknown>;
  cacheHit: boolean;
  controls: string[];
}

export interface ResearchRunResponse {
  run: Record<string, unknown>;
  summary: Record<string, unknown>;
  sources: Array<Record<string, unknown>>;
}

export interface ResearchSource {
  sourceId: string;
  sourceType?: string;
  title?: string | null;
  domain?: string | null;
  url?: string | null;
  normalizedUrl?: string | null;
  status?: string;
}

export interface ResearchSummaryItem {
  text: string;
  sourceIds?: string[];
  sourceLabel?: SourceLabel;
}

export interface ResearchSummaryData {
  facts?: ResearchSummaryItem[];
  keyword?: string;
  overview?: string;
  sections?: Array<{ heading: string; points: ResearchSummaryItem[] }>;
  titleIdeas?: string[];
  keywords?: string[];
  generatedInterpretation?: ResearchSummaryItem[];
  unverified?: ResearchSummaryItem[];
  userInput?: ResearchSummaryItem[];
  partial?: boolean;
  omitted?: string | null;
}

export interface ResearchListResponse {
  runs: Array<Record<string, unknown>>;
  nextCursor?: string;
}

export interface ActivityResponse {
  events: Array<Record<string, unknown>>;
  daily: Array<Record<string, unknown>>;
  range: { from: string; to: string };
}

// --- VOC (사용자의 목소리함: 운영자 문의 게시판) types and helpers -----------------
export type VocCategory = "inquiry" | "suggestion" | "bug" | "other";

export const VOC_CATEGORY_LABELS: Record<VocCategory, string> = {
  inquiry: "문의",
  suggestion: "제안",
  bug: "오류",
  other: "기타",
};

export const VOC_STATUS_LABELS: Record<VocStatus, string> = {
  new: "새 의견",
  reviewing: "검토 중",
  confirmed: "확인됨",
  archived: "보관됨",
};

export const VOC_LIMITS = { title: 100, body: 20000, reply: 5000 } as const;

// List entry returned by list-voc (admin-list-voc adds ownerId/ownerLoginId).
export interface VocSummary {
  vocId: string;
  title: string;
  category: VocCategory;
  hasReply: boolean;
  preview: string;
  status: VocStatus;
  createdAt: string;
  updatedAt: string;
  ownerId?: string;
  ownerLoginId?: string;
}

export interface VocReply {
  body: string;
  createdAt: string;
  updatedAt: string;
  authorLoginId: string;
}

// Full record returned by create/get/update/archive/admin-reply.
export interface VocRecord {
  vocId: string;
  category: VocCategory;
  title: string;
  body: string;
  status: VocStatus;
  createdAt: string;
  updatedAt: string;
  reply: VocReply | null;
}

export interface VocInput {
  category: VocCategory;
  title: string;
  body: string;
}

export interface VocListResult {
  records: VocSummary[];
  nextCursor?: string | null;
}

export const createVoc = (input: VocInput) =>
  postJson<{ voc: VocRecord }>({ action: "create-voc", ...input });
export const listVoc = (params: { status?: VocStatus; limit?: number; cursor?: string } = {}) =>
  postJson<VocListResult>({ action: "list-voc", ...params });
export const adminListVoc = (params: { status?: VocStatus; limit?: number; cursor?: string } = {}) =>
  postJson<VocListResult>({ action: "admin-list-voc", ...params });
export const getVoc = (vocId: string) => postJson<{ voc: VocRecord }>({ action: "get-voc", vocId });
export const updateVoc = (vocId: string, input: Partial<VocInput>) =>
  postJson<{ voc: VocRecord }>({ action: "update-voc", vocId, ...input });
export const archiveVoc = (vocId: string) =>
  postJson<{ voc: VocRecord }>({ action: "archive-voc", vocId });
export const adminReply = (ownerId: string, vocId: string, body: string) =>
  postJson<{ voc: VocRecord }>({ action: "admin-reply", ownerId, vocId, body });
export const adminGetVoc = (ownerId: string, vocId: string) =>
  postJson<{ voc: VocRecord }>({ action: "admin-get-voc", ownerId, vocId });
export const adminUpdateVocStatus = (ownerId: string, vocId: string, status: VocStatus) =>
  postJson<{ voc: VocRecord }>({ action: "admin-update-voc-status", userId: ownerId, vocId, status });
// --- Research (글 재료 수집) types and helpers ---------------------------------
export type ResearchStatus = "completed" | "partial" | "budget-exhausted" | "failed";

export interface ResearchUsage {
  requests?: number;
  inputChars?: number;
  outputTokens?: number;
  searchCalls?: number;
  cacheHits?: number;
  cacheMisses?: number;
}

export interface ResearchBudget {
  maxRequests?: number | null;
  maxInputChars?: number | null;
  maxOutputTokens?: number | null;
  maxSearchCalls?: number | null;
}

export interface ResearchRunSource extends ResearchSource {
  errorMessage?: string | null;
  errorCode?: string | null;
}

export interface ResearchRunRequest {
  keyword: string;
  links?: string[];
  budget?: ResearchBudget;
}

export type ResearchStage = "preparing" | "searching" | "collecting_sources" | "summarizing" | "saving";
export type ResearchTerminalStatus = "completed" | "partial" | "budget_exhausted" | "failed";

/** Additive progress fields; absent on older runs and cache hits. */
export interface ResearchProgressFields {
  stage?: ResearchStage | string | null;
  terminalStatus?: ResearchTerminalStatus | string | null;
  progressVersion?: number;
}

export interface ResearchRunResult extends ResearchProgressFields {
  runId: string;
  status: ResearchStatus | string;
  summary?: ResearchSummaryData;
  sources: ResearchRunSource[];
  usage: ResearchUsage;
  budget: ResearchBudget;
  cacheHit: boolean;
  controls: string[];
  keyword?: string;
  cacheExpiresAt?: string | null;
}

export interface ResearchRunSummary extends ResearchProgressFields {
  runId: string;
  status: ResearchStatus | string;
  requestedAt?: string;
  completedAt?: string;
  keyword?: string;
  overview?: string;
  usage?: ResearchUsage;
}

export const runResearch = (input: ResearchRunRequest) =>
  postJson<ResearchRunResult>({ action: "run-research", ...input });
export const getResearchRun = (runId: string) =>
  postJson<{ run: ResearchRunSummary; summary: ResearchSummaryData; sources: ResearchRunSource[] }>({
    action: "get-research-run",
    runId,
  });
export const listResearchRuns = (params: { limit?: number; cursor?: string } = {}) =>
  postJson<{ runs: ResearchRunSummary[]; nextCursor?: string | null }>({
    action: "list-research-runs",
    ...params,
  });

// --- Draft provenance (returned by generate-draft / get-result when research was used) ---
export interface DraftProvenanceSource {
  sourceId: string;
  title?: string;
  domain?: string;
  url?: string;
  sourceLabel?: SourceLabel;
}

export interface DraftProvenanceSegment {
  label: SourceLabel;
  text: string;
  sourceIds?: string[];
}

// A selected research run the server could not use (reason is a short code such as not_found).
export interface ExcludedResearchRun {
  runId: string;
  reason: string;
  retryable: boolean;
}

export interface DraftProvenance {
  draftId?: string;
  researchRunId?: string | null;
  researchRunIds?: string[];
  excludedResearchRuns?: ExcludedResearchRun[];
  researchStatus?: string;
  sources?: DraftProvenanceSource[];
  vocIds?: string[];
  segments?: DraftProvenanceSegment[];
  generalStyle?: boolean;
  createdAt?: string;
}

// --- Draft tier (Req 15.1, 15.2) ---------------------------------------------
// The server decides the tier: every approved member gets "quality". "lite" stays only for old drafts.
export type DraftTier = "quality" | "lite";

export type DraftProvider = "bedrock" | "gemini" | "own";

export interface DraftResponse {
  draftId: string;
  markdown: string;
  draftKey?: string;
  topK?: number;
  generalStyle?: boolean;
  provenance?: DraftProvenance;
  researchRunIds?: string[];
  excludedResearchRuns?: ExcludedResearchRun[];
  tier?: DraftTier;
  provider?: DraftProvider;
  liteRemaining?: number;
}

// get-usage response (only the fields the drafting view reads).
export interface GetUsageResponse {
  liteDrafts?: { used: number; limit: number };
}

export type AdminGeminiKeyAction =
  | "admin-gemini-key-status"
  | "admin-gemini-key-register"
  | "admin-gemini-key-rotate"
  | "admin-gemini-key-disable";
export interface GeminiKeyStatus {
  configured: boolean;
  status: "active" | "disabled" | "not_configured";
  createdAt?: string | null;
  rotatedAt?: string | null;
  lastUsedAt?: string | null;
  keyFingerprint?: string | null;
}

export const getGeminiKeyStatus = () =>
  postJson<GeminiKeyStatus>({ action: "admin-gemini-key-status" });
export const registerGeminiKey = (key: string) =>
  postJson<GeminiKeyStatus>({ action: "admin-gemini-key-register", key });
export const rotateGeminiKey = (key: string) =>
  postJson<GeminiKeyStatus>({ action: "admin-gemini-key-rotate", key });
export const disableGeminiKey = () =>
  postJson<GeminiKeyStatus>({ action: "admin-gemini-key-disable" });

export interface AdminCostRow {
  provider: string;
  modelId: string;
  calls: number;
  inputTokens: number;
  outputTokens: number;
  cacheHits: number;
  failedCalls: number;
  pricingStatus: "registered" | "unregistered" | string;
  estimatedUsd: number | null;
  currency: string;
  pricingNote?: string | null;
}

export interface AdminCostTotals {
  calls: number;
  inputTokens: number;
  outputTokens: number;
  cacheHits: number;
  failedCalls: number;
  pricedTotalUsd: number;
  currency: string;
}

export interface AdminCostUser {
  userId: string;
  loginId: string;
  role: "admin" | "member" | string;
  rows: AdminCostRow[];
  totals: AdminCostTotals;
  unpricedUsage: AdminCostRow[];
  empty: boolean;
}

export interface AdminCostSummary {
  month: string;
  users: AdminCostUser[];
  totals: AdminCostTotals;
  unpricedTotals: AdminCostTotals & { rows: AdminCostRow[] };
  currency: string;
  empty: boolean;
}

export const getAdminCostSummary = (month: string) =>
  postJson<AdminCostSummary>({ action: "admin-cost-summary", month });

export const IGNORED_IDENTITY_FIELDS = ["userId", "loginId", "s3Key", "key", "userPrefix"] as const;

// --- Draft_Session chat client (task 4.3; Req 6.1-6.9, 12.3, 12.4) -----------------------------
export interface DraftSessionSummary {
  sessionId: string;
  draftId: string;
  title?: string | null;
  status?: string;
  createdAt?: string;
  updatedAt?: string;
  latestTurnNo?: number;
}

export interface ChatTurn {
  sessionId?: string;
  turnNo: number;
  clientTurnId?: string;
  userMessage: string;
  assistantMessage: string;
  status?: string;
  createdAt?: string;
}

export interface DraftSessionSnapshot {
  session: DraftSessionSummary;
  turns: ChatTurn[];
  markdown: string;
  provenanceSourceIds?: string[];
}

export interface ChatTurnResponse {
  session: DraftSessionSummary;
  turn: ChatTurn;
  markdown: string;
  replayed?: boolean;
}

export type ChatStreamOutcome =
  | { kind: "completed"; result: ChatTurnResponse; streamed: boolean; status: "completed" | "completed_with_fallback" }
  | { kind: "interrupted"; retryable: boolean; reason: string; lastSeq: number };

function toChatOutcome(event: Record<string, unknown>, streamed: boolean): ChatStreamOutcome | null {
  if (event.event === "chat.completed") {
    const status = event.status === "completed_with_fallback" ? "completed_with_fallback" : "completed";
    return { kind: "completed", result: event.result as ChatTurnResponse, streamed: streamed && status === "completed", status };
  }
  if (event.event === "chat.interrupted") {
    return {
      kind: "interrupted",
      retryable: event.retryable !== false,
      reason: typeof event.reason === "string" ? event.reason : "stream_interrupted",
      lastSeq: typeof event.lastSeq === "number" ? event.lastSeq : 0,
    };
  }
  return null;
}

/**
 * Send one chat turn, streaming when both sides support it and using `sync` (send-chat-turn) otherwise.
 * `body` carries sessionId, message, clientTurnId (also used as requestId, so a repeat is idempotent).
 */
export async function sendChatTurnStreaming(
  body: Record<string, unknown> & { clientTurnId: string },
  sync: () => Promise<ChatTurnResponse>,
  handlers: DraftStreamHandlers = {},
): Promise<ChatStreamOutcome> {
  const syncOutcome = async (): Promise<ChatStreamOutcome> => ({
    kind: "completed",
    result: await sync(),
    streamed: false,
    status: "completed",
  });
  if (!(await getStreamCapabilities()).streaming) return syncOutcome();

  const request = { ...body, action: "stream-chat-turn", requestId: body.clientTurnId, stream: true };
  let res: Response;
  try {
    res = await postStream(request);
  } catch (err) {
    if (err instanceof ApiRequestError && (err.status === 0 || STREAM_UNAVAILABLE_STATUS.has(err.status))) {
      return syncOutcome();
    }
    throw err;
  }
  let lastSeq = 0;
  try {
    for await (const event of readNdjson(res)) {
      if (event.event === "chat.delta" && typeof event.text === "string") {
        lastSeq = typeof event.seq === "number" ? event.seq : lastSeq + 1;
        handlers.onDelta?.(event.text, lastSeq);
        continue;
      }
      const outcome = toChatOutcome(event, true);
      if (outcome) return outcome;
    }
  } catch {
    // cut mid-stream: look for the saved result below
  }
  try {
    const replay = await postStream(request);
    for await (const event of readNdjson(replay)) {
      const outcome = toChatOutcome(event, false);
      if (outcome?.kind === "completed") return { ...outcome, status: "completed_with_fallback", streamed: false };
      if (outcome) return outcome;
    }
  } catch {
    // no saved result reachable
  }
  return { kind: "interrupted", retryable: true, reason: "stream_cut", lastSeq };
}

// --- 내 API key (members' own AI provider keys) -------------------------------------------------
// The key is sent once on register and never comes back; responses carry only a hint like "sk-ant…9Qz".
export type OwnProvider = "anthropic" | "openai" | "google";

export const OWN_PROVIDER_LABEL: Record<OwnProvider, string> = {
  anthropic: "Claude (Anthropic)",
  openai: "ChatGPT (OpenAI)",
  google: "Gemini (Google)",
};

export interface OwnKeyEntry {
  provider: OwnProvider;
  label: string;
  model: string;
  keyHint: string;
  keyFingerprint: string;
  createdAt: string;
  updatedAt: string;
  lastUsedAt: string | null;
  active: boolean;
}

export interface OwnKeyStatus {
  providers: OwnKeyEntry[];
  active: OwnProvider | null;
  models?: string[];
}

// Request bodies; views send them with postJson so tests can stub one function.
export const ownKeyRequest = {
  status: () => ({ action: "user-key-status" }),
  register: (provider: OwnProvider, apiKey: string) => ({ action: "user-key-register", provider, apiKey }),
  select: (provider: OwnProvider, model?: string) => ({ action: "user-key-select", provider, ...(model ? { model } : {}) }),
  remove: (provider: OwnProvider) => ({ action: "user-key-delete", provider }),
  models: (provider: OwnProvider) => ({ action: "user-key-models", provider }),
};


/** The selected own key, e.g. { provider: "anthropic", model: "claude-opus-4-1" }, or null. */
export function activeOwnKey(status: OwnKeyStatus | null | undefined): OwnKeyEntry | null {
  return status?.providers.find((p) => p.active) ?? null;
}