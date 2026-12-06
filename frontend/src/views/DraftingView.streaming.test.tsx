// Task 1.2 baseline (Req 4.1-4.6, 12.1, 12.4): drafting UI behavior before streaming exists.
// Tests named "current ..." pin behavior the spec wants to change; later tasks update them.
// No real provider or network: postJson is a fake that never emits deltas.
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { DraftingView } from "./DraftingView";
import draftingSource from "./DraftingView.tsx?raw";
import * as api from "../api";

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({
    user: { loginId: "member1", name: "멤버", role: "member" },
    notice: null,
    login: async () => {},
    register: async () => "",
    logout: () => {},
    replaceToken: () => {},
  }),
}));

const FULL_MARKDOWN = "# 제목\n\n완성된 본문";
const DELTAS = ["# 제목\n\n", "완성된 ", "본문"];

type Body = Record<string, unknown>;

/** Fake backend: generate-draft handled by `onGenerate`. */
function wireApi(onGenerate: (body: Body, attempt: number) => Promise<unknown>) {
  const generateCalls: Body[] = [];
  vi.spyOn(api, "postJson").mockImplementation((async (body: Body) => {
    if (body.action === "generate-draft") {
      generateCalls.push(body);
      return onGenerate(body, generateCalls.length);
    }
    return {};
  }) as never);
  return { generateCalls };
}

async function clickGenerate() {
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));
}

beforeEach(() => {
  vi.spyOn(Storage.prototype, "setItem");
});
afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

test("sync fallback shows no text before the response, then types it out and settles on the full Markdown", async () => {
  let release!: (v: unknown) => void;
  wireApi(() => new Promise((resolve) => (release = resolve)));
  render(<DraftingView />);

  await clickGenerate();
  await waitFor(() => expect(screen.getByRole("button", { name: /초안 생성/ })).toBeDisabled());
  expect(screen.queryByLabelText("초안 결과")).not.toBeInTheDocument();
  for (const delta of DELTAS) expect(screen.queryByText(delta.trim())).not.toBeInTheDocument();

  release({ draftId: "d1", markdown: FULL_MARKDOWN });
  // typing effect: a partial preview is shown while the request is still "loading"
  const preview = await screen.findByLabelText("초안 작성 중 미리보기");
  expect(FULL_MARKDOWN.startsWith(preview.textContent ?? "")).toBe(true);
  expect(screen.queryByLabelText("초안 결과")).not.toBeInTheDocument();
  // the settled result replaces the preview with the complete Markdown
  const result = await screen.findByLabelText("초안 결과");
  expect(result).toHaveTextContent("완성된 본문");
  expect(screen.queryByLabelText("초안 작성 중 미리보기")).not.toBeInTheDocument();
});

test("sync request keeps the unchanged contract: no requestId or streaming capability field", async () => {
  const { generateCalls } = wireApi(async () => ({ draftId: "d1", markdown: FULL_MARKDOWN }));
  render(<DraftingView />);

  await clickGenerate();
  await screen.findByLabelText("초안 결과");

  expect(generateCalls).toHaveLength(1);
  for (const key of ["requestId", "stream", "streaming", "capabilities"]) {
    expect(generateCalls[0]).not.toHaveProperty(key);
  }
});

test("current: a failed request (cut/save failure) shows the error, no partial draft, and can be retried", async () => {
  const { generateCalls } = wireApi(async (_body, attempt) => {
    if (attempt === 1) throw new api.ApiRequestError(502, "internal_error", "저장 실패");
    return { draftId: "d2", markdown: FULL_MARKDOWN };
  });
  render(<DraftingView />);

  await clickGenerate();
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("internal_error");
  expect(alert.textContent).toContain("저장 실패");
  expect(screen.queryByLabelText("초안 결과")).not.toBeInTheDocument();
  // Button is usable again: the user retries without reloading.
  expect(screen.getByRole("button", { name: "초안 생성" })).toBeEnabled();

  await clickGenerate();
  expect(await screen.findByLabelText("초안 결과")).toHaveTextContent("완성된 본문");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();

  // The retry is a brand-new request: nothing identifies it as a retry of the first.
  expect(generateCalls).toHaveLength(2);
  expect(generateCalls[1]).toEqual(generateCalls[0]);
});

test("the view delegates transport to api.ts (no EventSource, stream reader or Function URL in the view)", () => {
  expect(draftingSource).toMatch(/generateDraftStreaming/);
  expect(draftingSource).not.toMatch(/EventSource|getReader\(|ReadableStream|TextDecoder|stream-draft|stream-chat-turn|functionUrl/i);
});

test("streamed deltas appear in order as they arrive and the saved Markdown settles the final text", async () => {
  vi.spyOn(api, "postJson").mockImplementation((async () => {
    return {};
  }) as never);
  let finish!: () => void;
  const gate = new Promise<void>((resolve) => (finish = resolve));
  vi.spyOn(api, "generateDraftStreaming").mockImplementation((async (_b: Body, _sync: unknown, handlers: api.DraftStreamHandlers) => {
    handlers.onDelta?.(DELTAS[0], 1);
    handlers.onDelta?.(DELTAS[1], 2);
    await gate;
    handlers.onDelta?.(DELTAS[2], 3);
    // the saved body differs from the raw deltas (placeholder normalization): the saved one wins
    return { kind: "completed", streamed: true, status: "completed", draft: { draftId: "d9", markdown: "# 제목\n\n완성된 본문 (저장본)" } };
  }) as never);
  render(<DraftingView />);

  await clickGenerate();
  const preview = await screen.findByLabelText("초안 작성 중 미리보기");
  await waitFor(() => expect(preview).toHaveTextContent("완성된"));
  expect(preview.textContent).toBe(DELTAS[0] + DELTAS[1]);
  expect(screen.queryByLabelText("초안 결과")).not.toBeInTheDocument();

  finish();
  const result = await screen.findByLabelText("초안 결과");
  expect(result.textContent).toBe("# 제목\n\n완성된 본문 (저장본)");
  expect(screen.queryByLabelText("초안 작성 중 미리보기")).not.toBeInTheDocument();
});

test("an interrupted stream shows the reason apart from the last shown text and allows retry", async () => {
  vi.spyOn(api, "postJson").mockImplementation((async () => {
    return {};
  }) as never);
  const ids: string[] = [];
  vi.spyOn(api, "generateDraftStreaming").mockImplementation((async (_b: Body, _s: unknown, handlers: api.DraftStreamHandlers, requestId: string) => {
    ids.push(requestId);
    if (ids.length === 1) {
      handlers.onDelta?.(DELTAS[0], 1);
      return { kind: "interrupted", retryable: true, reason: "stream_cut", lastSeq: 1 };
    }
    return { kind: "completed", streamed: true, status: "completed", draft: { draftId: "d2", markdown: FULL_MARKDOWN } };
  }) as never);
  render(<DraftingView />);

  await clickGenerate();
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("연결이 중간에 끊겼어요");
  expect(alert.textContent).toContain("저장되지 않았어요");
  expect(alert.textContent).not.toContain("제목"); // the reason does not contain the shown text
  expect(screen.getByLabelText("중단 전 표시된 본문").textContent).toBe(DELTAS[0]);
  expect(screen.queryByLabelText("초안 결과")).not.toBeInTheDocument();

  await clickGenerate();
  expect(await screen.findByLabelText("초안 결과")).toHaveTextContent("완성된 본문");
  expect(screen.queryByLabelText("중단 전 표시된 본문")).not.toBeInTheDocument();
  expect(ids).toHaveLength(2);
  expect(ids[1]).toBe(ids[0]); // retry reuses the request id so the server can replay a saved result
});

test("a stream that completed through the saved result says so", async () => {
  vi.spyOn(api, "postJson").mockImplementation((async () => {
    return {};
  }) as never);
  vi.spyOn(api, "generateDraftStreaming").mockResolvedValue({
    kind: "completed", streamed: false, status: "completed_with_fallback", draft: { draftId: "d3", markdown: FULL_MARKDOWN },
  } as never);
  render(<DraftingView />);

  await clickGenerate();
  expect(await screen.findByLabelText("초안 결과")).toHaveTextContent("완성된 본문");
  expect(screen.getByText(/저장된 완성본을 대신 불러왔어요/)).toBeInTheDocument();
});

