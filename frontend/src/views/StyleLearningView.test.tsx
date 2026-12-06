import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { StyleLearningView } from "./StyleLearningView";
import * as api from "../api";

// The view reads the session user through useAuth(); the tests choose the role.
const auth = vi.hoisted(() => ({
  user: null as { loginId: string; name: string; role: "member" | "admin" } | null,
}));
vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({
    user: auth.user,
    notice: null,
    login: async () => {},
    register: async () => "",
    logout: () => {},
    replaceToken: () => {},
  }),
}));

type Handler = (body: Record<string, unknown>) => unknown;

// Routes postJson by action. No grant action is expected anymore.
function mockApi(handlers: Record<string, Handler> = {}) {
  return vi.spyOn(api, "postJson").mockImplementation((async (body: Record<string, unknown>) => {
    const handler = handlers[body.action as string];
    if (handler) return handler(body);
    if (body.action === "get-learning-status") return { processedPosts: 0, chunks: 0, posts: [] };
    throw new Error(`unexpected action ${String(body.action)}`);
  }) as never);
}

function callsFor(spy: ReturnType<typeof mockApi>, action: string) {
  return spy.mock.calls.filter(([body]) => body.action === action);
}

beforeEach(() => {
  auth.user = { loginId: "member1", name: "멤버", role: "member" };
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

// security note card (task 19.1): shown, factual, no overclaims
test("shows the security note without absolute claims", () => {
  mockApi();
  render(<StyleLearningView />);
  const card = screen.getByRole("region", { name: "내 글은 나만 볼 수 있어요" });
  expect(card).toBeInTheDocument();
  expect(card.querySelectorAll("li")).toHaveLength(4);
  expect(card.textContent).toContain("AWS Bedrock");
  expect(card.textContent).not.toMatch(/완벽|절대|100%/);
});

// renders the core fields; neither a token field nor a grant dropdown exists
test("renders url and maxPosts without a token field or grant select", () => {
  mockApi();
  render(<StyleLearningView />);
  expect(screen.getByLabelText("AI에게 학습시킬 나의 블로그 URL")).toBeInTheDocument();
  expect(screen.getByLabelText("AI에게 학습시킬 포스트 수")).toBeInTheDocument();
  expect(screen.queryByLabelText("토큰")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("AI 서비스 토큰 사용 권한")).not.toBeInTheDocument();
});

// An approved member starts learning at once: no grant selection, no grantId, no grant list request.
test("submits learn-style without grantId and renders status and failedPosts", async () => {
  const postJson = mockApi({
    "learn-style": () => ({
      runId: "run-abc",
      status: "completed",
      processedPosts: 12,
      chunks: 143,
      failedPosts: ["p4"],
    }),
  });

  render(<StyleLearningView />);

  fireEvent.change(screen.getByLabelText("AI에게 학습시킬 나의 블로그 URL"), {
    target: { value: "https://blog.naver.com/me" },
  });
  const button = screen.getByRole("button", { name: "학습 시작" });
  expect(button).toBeEnabled();
  fireEvent.click(button);

  await waitFor(() => expect(callsFor(postJson, "learn-style")).toHaveLength(1));
  const call = callsFor(postJson, "learn-style")[0];
  expect(call).toHaveLength(1); // no token argument; the session token is attached by api.ts
  expect(call[0]).toMatchObject({
    action: "learn-style",
    blogUrl: "https://blog.naver.com/me",
    maxPosts: 15,
  });
  expect(call[0]).not.toHaveProperty("grantId");
  expect(callsFor(postJson, "grant-list-mine")).toHaveLength(0);

  expect(await screen.findByText("상태: completed")).toBeInTheDocument();
  expect(screen.getByText(/처리된 포스트: 12/)).toBeInTheDocument();
  expect(screen.getByText("p4")).toBeInTheDocument();
});

// in-progress response -> resume button appears
test("surfaces runId and allows resume on in-progress", async () => {
  mockApi({
    "learn-style": () => ({ runId: "run-xyz", status: "in-progress", checkpoint: { done: 5 } }),
  });

  render(<StyleLearningView />);
  fireEvent.click(screen.getByRole("button", { name: "학습 시작" }));

  expect(await screen.findByText("runId: run-xyz")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "이어서 학습" })).toBeInTheDocument();
});

// an admin sends learn-style the same way
test("admin learn-style carries no grantId either", async () => {
  auth.user = { loginId: "admin", name: "관리자", role: "admin" };
  const postJson = mockApi({
    "learn-style": () => ({ runId: "r1", status: "completed", processedPosts: 1, chunks: 2 }),
  });
  render(<StyleLearningView />);

  fireEvent.click(screen.getByRole("button", { name: "학습 시작" }));

  await waitFor(() => expect(callsFor(postJson, "learn-style")).toHaveLength(1));
  expect(callsFor(postJson, "learn-style")[0][0]).not.toHaveProperty("grantId");
  expect(callsFor(postJson, "grant-list-mine")).toHaveLength(0);
});

// a 403 shows the backend message in the error area and requests no grant list
test("shows the backend message on 403 forbidden without reloading grants", async () => {
  const postJson = mockApi({
    "learn-style": () => {
      throw new api.ApiRequestError(403, "forbidden", "계정이 승인되지 않았습니다.");
    },
  });
  render(<StyleLearningView />);

  fireEvent.click(screen.getByRole("button", { name: "학습 시작" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("forbidden: 계정이 승인되지 않았습니다.");
  expect(callsFor(postJson, "grant-list-mine")).toHaveLength(0);
});

test("preview needs only the URL and sends no grantId", async () => {
  const postJson = mockApi({
    "preview-learning-sources": () => ({ count: 1, posts: [{ postId: "p1", title: "첫 글" }] }),
  });
  render(<StyleLearningView />);

  fireEvent.change(screen.getByLabelText("AI에게 학습시킬 나의 블로그 URL"), {
    target: { value: "https://blog.naver.com/me" },
  });
  fireEvent.click(screen.getByRole("button", { name: "공개 포스트 미리보기" }));

  expect(await screen.findByText(/첫 글/)).toBeInTheDocument();
  const call = callsFor(postJson, "preview-learning-sources")[0];
  expect(call).toHaveLength(1);
  expect(call[0]).not.toHaveProperty("grantId");
});
test("a learned post opens its text and its title (ID) can be renamed", async () => {
  let posts = [{ postId: "첫 글", chunkCount: 2 }];
  const spy = mockApi({
    "get-learning-status": () => ({ processedPosts: posts.length, chunks: 2, posts }),
    "get-learning-post": (body) => ({ postId: body.postId, text: "학습한 첫 글의 본문입니다." }),
    "rename-learning-post": (body) => {
      posts = [{ postId: String(body.newPostId), chunkCount: 2 }];
      return { postId: body.newPostId, renamed: true };
    },
  });
  render(<StyleLearningView />);

  fireEvent.click(await screen.findByRole("button", { name: /첫 글/ }));
  expect(await screen.findByLabelText("학습한 글 내용")).toHaveTextContent("학습한 첫 글의 본문입니다.");
  expect(callsFor(spy, "get-learning-post")[0][0]).toEqual({ action: "get-learning-post", postId: "첫 글" });

  fireEvent.change(screen.getByLabelText("포스트 제목 (ID)"), { target: { value: "새 제목" } });
  fireEvent.click(screen.getByRole("button", { name: "제목 변경" }));

  await waitFor(() => expect(callsFor(spy, "rename-learning-post")).toHaveLength(1));
  expect(callsFor(spy, "rename-learning-post")[0][0]).toEqual({ action: "rename-learning-post", postId: "첫 글", newPostId: "새 제목" });
  expect(await screen.findByText("제목을 바꿨어요.")).toBeInTheDocument();
  // the list behind the dialog is reloaded with the new title
  await waitFor(() => expect(callsFor(spy, "get-learning-status").length).toBeGreaterThanOrEqual(2));
});