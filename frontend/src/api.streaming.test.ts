// Task 3.3: streaming client with capability negotiation and deterministic sync fallback.
// fetch is a fake; no network, provider or AWS.
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const STREAM_URL = "https://stream.example.test/";

function ndjson(events: Array<Record<string, unknown>>, cutAfter?: number): Response {
  const lines = events.map((e) => JSON.stringify(e) + "\n");
  const chunks = cutAfter === undefined ? lines : lines.slice(0, cutAfter);
  const encoder = new TextEncoder();
  let i = 0;
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (i < chunks.length) controller.enqueue(encoder.encode(chunks[i++]));
      else if (cutAfter !== undefined) controller.error(new Error("connection reset"));
      else controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { "content-type": "application/x-ndjson" } });
}

const json = (status: number, data: unknown) => new Response(JSON.stringify(data), { status });
const caps = (streaming = true) => json(200, { protocol: "ndjson-v1", streaming });
const DRAFT = { draftId: "d1", markdown: "# 제목\n\n저장본" };
const STARTED = { event: "draft.started", streaming: true };
const DELTA = (seq: number, text: string) => ({ event: "draft.delta", seq, text });
const COMPLETED = { event: "draft.completed", status: "completed", result: DRAFT };

async function load(streamUrl: string | undefined) {
  vi.resetModules();
  vi.stubEnv("VITE_MABLOP_STREAM_URL", streamUrl ?? "");
  return import("./api");
}

let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const syncDraft = { draftId: "sync", markdown: "# 동기" };

test("without a stream URL the sync call runs and the stream endpoint is never contacted", async () => {
  const api = await load(undefined);
  const sync = vi.fn().mockResolvedValue(syncDraft);

  const out = await api.generateDraftStreaming({ title: "t" }, sync);

  expect(out).toMatchObject({ kind: "completed", streamed: false, status: "completed", draft: syncDraft });
  expect(sync).toHaveBeenCalledTimes(1);
  expect(fetchMock).not.toHaveBeenCalled();
});

test("capability answer streaming=false (or an error) keeps the sync path", async () => {
  const api = await load(STREAM_URL);
  fetchMock.mockResolvedValueOnce(caps(false));
  const sync = vi.fn().mockResolvedValue(syncDraft);

  expect((await api.generateDraftStreaming({}, sync)).kind).toBe("completed");
  expect(sync).toHaveBeenCalledTimes(1);
  expect(fetchMock).toHaveBeenCalledTimes(1); // only the capability probe

  api.resetStreamCapabilities();
  fetchMock.mockRejectedValueOnce(new Error("down"));
  await api.generateDraftStreaming({}, sync);
  expect(sync).toHaveBeenCalledTimes(2);
});

test("deltas are delivered in order and the saved Markdown from the completed event wins", async () => {
  const api = await load(STREAM_URL);
  fetchMock.mockResolvedValueOnce(caps()).mockResolvedValueOnce(ndjson([STARTED, DELTA(1, "# 제목\n\n"), DELTA(2, "![img-9] 본문"), COMPLETED]));
  const seen: Array<[number, string]> = [];

  const out = await api.generateDraftStreaming({ title: "t" }, vi.fn(), { onDelta: (t, s) => seen.push([s, t]) }, "req-1");

  expect(seen).toEqual([[1, "# 제목\n\n"], [2, "![img-9] 본문"]]);
  expect(out).toMatchObject({ kind: "completed", streamed: true, status: "completed", draft: DRAFT });
  const sent = JSON.parse(fetchMock.mock.calls[1][1].body);
  expect(sent).toMatchObject({ action: "stream-draft", requestId: "req-1", stream: true, title: "t" });
});

test("stream endpoint unreachable before any event falls back to the sync call", async () => {
  const api = await load(STREAM_URL);
  fetchMock.mockResolvedValueOnce(caps()).mockRejectedValueOnce(new Error("offline"));
  const sync = vi.fn().mockResolvedValue(syncDraft);

  const out = await api.generateDraftStreaming({}, sync);

  expect(out).toMatchObject({ kind: "completed", streamed: false, draft: syncDraft });
});

test("a cut stream asks for the saved result and reports completed_with_fallback", async () => {
  const api = await load(STREAM_URL);
  fetchMock
    .mockResolvedValueOnce(caps())
    .mockResolvedValueOnce(ndjson([STARTED, DELTA(1, "# 제"), DELTA(2, "목")], 3))
    .mockResolvedValueOnce(ndjson([{ event: "draft.started", streaming: false, replayed: true }, COMPLETED]));
  const seen: string[] = [];

  const out = await api.generateDraftStreaming({}, vi.fn(), { onDelta: (t) => seen.push(t) }, "req-2");

  expect(seen).toEqual(["# 제", "목"]);
  expect(out).toMatchObject({ kind: "completed", status: "completed_with_fallback", streamed: false, draft: DRAFT });
  expect(JSON.parse(fetchMock.mock.calls[2][1].body).requestId).toBe("req-2");
});

test("a cut stream with no saved result is stream_interrupted and retryable, with the last sequence", async () => {
  const api = await load(STREAM_URL);
  fetchMock
    .mockResolvedValueOnce(caps())
    .mockResolvedValueOnce(ndjson([STARTED, DELTA(1, "a"), DELTA(2, "b")], 3))
    .mockRejectedValueOnce(new Error("offline"));

  const out = await api.generateDraftStreaming({}, vi.fn());

  expect(out).toEqual({ kind: "interrupted", retryable: true, reason: "stream_cut", lastSeq: 2 });
});

test("a server interrupted event is passed through", async () => {
  const api = await load(STREAM_URL);
  fetchMock.mockResolvedValueOnce(caps()).mockResolvedValueOnce(
    ndjson([STARTED, DELTA(1, "a"), { event: "draft.interrupted", status: "stream_interrupted", retryable: false, reason: "quota_exceeded", lastSeq: 1 }]),
  );

  expect(await api.generateDraftStreaming({}, vi.fn())).toEqual({
    kind: "interrupted", retryable: false, reason: "quota_exceeded", lastSeq: 1,
  });
});

test("HTTP errors from the stream endpoint surface as ApiRequestError (no silent sync retry)", async () => {
  const api = await load(STREAM_URL);
  fetchMock.mockResolvedValueOnce(caps()).mockResolvedValueOnce(json(409, { error: { code: "conflict", message: "처리 중" } }));
  const sync = vi.fn();

  await expect(api.generateDraftStreaming({}, sync)).rejects.toMatchObject({ status: 409, code: "conflict" });
  expect(sync).not.toHaveBeenCalled();
});
