// Task 4.3: 본문 디벨롭하기 chat turns, error retry, state reset on Draft change, duplicate suppression.
// postJson is a fake; no network, provider or AWS.
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { ResultView, isSameDisplayText } from "./ResultView";
import * as api from "../api";
import { ApiRequestError } from "../api";

afterEach(() => {
  vi.restoreAllMocks();
});

const A = { draftId: "draft-a", title: "글 A", createdAt: "2025-01-02T00:00:00.000Z" };
const B = { draftId: "draft-b", title: "글 B", createdAt: "2025-01-01T00:00:00.000Z" };

interface Options {
  provenance?: Record<string, unknown>;
  sendError?: boolean;
  sessions?: Array<Record<string, unknown>>;
}

function wire(opts: Options = {}) {
  const calls: Record<string, unknown>[] = [];
  let failNext = opts.sendError === true;
  vi.spyOn(api, "postJson").mockImplementation(async (body) => {
    calls.push(body);
    switch (body.action) {
      case "list-drafts":
        return { drafts: [A, B] } as never;
      case "get-result":
        return {
          markdown: body.id === "draft-a" ? "# A\n\n본문 A" : "# B\n\n본문 B",
          provenance: body.id === "draft-a" ? opts.provenance : undefined,
        } as never;
      case "list-draft-sessions":
        return { sessions: opts.sessions ?? [] } as never;
      case "get-draft-session":
        return {
          session: { sessionId: "s1", draftId: "draft-a", latestTurnNo: 2 },
          turns: [
            { turnNo: 2, userMessage: "두번째", assistantMessage: "답2" },
            { turnNo: 1, userMessage: "첫번째", assistantMessage: "답1" },
          ],
          markdown: "# A\n\n수정본 2",
        } as never;
      case "create-draft-session":
        return { session: { sessionId: "s-new", draftId: body.draftId }, turns: [], markdown: "" } as never;
      case "send-chat-turn":
        if (failNext) {
          failNext = false;
          throw new ApiRequestError(502, "provider_error", "마블로브 응답을 생성하지 못했습니다. 저장된 본문은 그대로입니다.");
        }
        return {
          session: { sessionId: body.sessionId },
          turn: { turnNo: 1, userMessage: body.message, assistantMessage: "고쳤어요" },
          markdown: "# A\n\n고친 본문",
        } as never;
      default:
        return {} as never;
    }
  });
  return calls;
}

const callsOf = (calls: Record<string, unknown>[], action: string) => calls.filter((c) => c.action === action);

test("the tab heading is 본문 디벨롭하기", async () => {
  wire();
  render(<ResultView />);
  expect(await screen.findByRole("heading", { name: "본문 디벨롭하기" })).toBeInTheDocument();
});

test("opens the draft's existing session and lists turns in turn order", async () => {
  const calls = wire({ sessions: [{ sessionId: "s1", draftId: "draft-a" }] });
  render(<ResultView />);
  fireEvent.click(await screen.findByText(A.title));
  const list = await screen.findByRole("list", { name: "대화 기록" });
  const items = within(list).getAllByRole("listitem");
  expect(items.map((li) => li.getAttribute("data-turn-no"))).toEqual(["1", "2"]);
  expect(callsOf(calls, "get-draft-session")).toEqual([{ action: "get-draft-session", sessionId: "s1" }]);
  // the latest saved Markdown replaces the opened body
  await waitFor(() => expect(screen.getByLabelText("생성된 마크다운")).toHaveTextContent("수정본 2"));
});

test("sending a turn creates the session, uses the sync fallback and shows the latest body", async () => {
  const calls = wire();
  render(<ResultView />);
  fireEvent.click(await screen.findByText(A.title));
  const input = await screen.findByLabelText("수정 요청");
  fireEvent.change(input, { target: { value: "더 짧게" } });
  fireEvent.click(screen.getByRole("button", { name: "보내기" }));

  await waitFor(() => expect(screen.getByLabelText("생성된 마크다운")).toHaveTextContent("고친 본문"));
  expect(callsOf(calls, "create-draft-session")).toEqual([{ action: "create-draft-session", draftId: "draft-a" }]);
  const send = callsOf(calls, "send-chat-turn")[0];
  expect(send).toMatchObject({ sessionId: "s-new", message: "더 짧게" });
  expect(typeof send.clientTurnId).toBe("string");
  expect(send).not.toHaveProperty("grantId");
  expect(within(screen.getByRole("list", { name: "대화 기록" })).getByText("고쳤어요")).toBeInTheDocument();
});

test("a provider error keeps body and history and retry reuses the same clientTurnId", async () => {
  const calls = wire({ sendError: true });
  render(<ResultView />);
  fireEvent.click(await screen.findByText(A.title));
  fireEvent.change(await screen.findByLabelText("수정 요청"), { target: { value: "고쳐줘" } });
  fireEvent.click(screen.getByRole("button", { name: "보내기" }));

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("마블로브 응답을 생성하지 못했습니다");
  expect(screen.getByLabelText("생성된 마크다운")).toHaveTextContent("본문 A");
  expect(screen.getByText("고쳐줘")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /다시 시도/ }));
  await waitFor(() => expect(screen.getByLabelText("생성된 마크다운")).toHaveTextContent("고친 본문"));
  const sends = callsOf(calls, "send-chat-turn");
  expect(sends).toHaveLength(2);
  expect(sends[1].clientTurnId).toBe(sends[0].clientTurnId);
  expect(callsOf(calls, "create-draft-session")).toHaveLength(1);
});

test("selecting another Draft clears the previous provenance, source count and material panel", async () => {
  wire({
    provenance: {
      sources: [{ sourceId: "s1", title: "출처1", url: "https://a.example/p" }],
      segments: [{ label: "fact", text: "사실 문장", sourceIds: ["s1"] }],
    },
  });
  render(<ResultView />);
  fireEvent.click(await screen.findByText(A.title));
  const panel = await screen.findByLabelText("사용한 글 재료");
  expect(panel).toHaveTextContent("출처 1개");

  fireEvent.click(screen.getByText(B.title));
  await waitFor(() => expect(screen.getByLabelText("생성된 마크다운")).toHaveTextContent("본문 B"));
  expect(screen.queryByLabelText("사용한 글 재료")).not.toBeInTheDocument();
  expect(screen.queryByText(/출처 \d+개/)).not.toBeInTheDocument();
});

test("material text equal to the body is shown once; different text gets its own area", async () => {
  wire({
    provenance: {
      sources: [{ sourceId: "s1", title: "출처1", url: "https://a.example/p" }],
      segments: [{ label: "fact", text: "# A\n\n본문   A", sourceIds: ["s1"] }],
    },
  });
  const { unmount } = render(<ResultView />);
  fireEvent.click(await screen.findByText(A.title));
  await screen.findByLabelText("생성된 마크다운");
  expect(screen.queryByLabelText("사용한 글 재료")).not.toBeInTheDocument();
  unmount();

  wire({
    provenance: {
      sources: [{ sourceId: "s1", title: "출처1", url: "https://a.example/p" }],
      segments: [{ label: "fact", text: "전혀 다른 재료", sourceIds: ["s1"] }],
    },
  });
  render(<ResultView />);
  fireEvent.click(await screen.findByText(A.title));
  expect(await screen.findByLabelText("사용한 글 재료")).toHaveTextContent("전혀 다른 재료");
  expect(screen.getByLabelText("생성된 마크다운")).toBeInTheDocument();
});

test("isSameDisplayText ignores whitespace and markdown markers but not empty text", () => {
  expect(isSameDisplayText("# 제목\n\n**본문**  글", "제목 본문 글")).toBe(true);
  expect(isSameDisplayText("본문", "다른 글")).toBe(false);
  expect(isSameDisplayText("", "")).toBe(false);
});
