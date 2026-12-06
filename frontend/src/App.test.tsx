import { render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import * as api from "./api";
import { SESSION_KEY } from "./auth/session";

function seedSession(role: "admin" | "member") {
  localStorage.setItem(
    SESSION_KEY,
    JSON.stringify({
      token: "t",
      expiresAt: new Date(Date.now() + 3600_000).toISOString(),
      user: { loginId: "user1", name: "사용자", role },
    }),
  );
}

// Views call the API on mount; answer with empty data so no network is used.
function mockApi() {
  return vi.spyOn(api, "postJson").mockImplementation((async (body: Record<string, unknown>) => {
    if (body.action === "get-learning-status") return { processedPosts: 0, chunks: 0, posts: [] };
    if (body.action === "list-research-runs") return { runs: [] };
    return { drafts: [] };
  }) as never);
}

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

// Smoke test: without a session only the login screen is shown.
test("shows the login view and no tabs when there is no session", () => {
  mockApi();
  render(<App />);
  expect(screen.getByRole("heading", { name: "MABLOP" })).toBeInTheDocument();
  expect(screen.queryByRole("navigation", { name: "주요 기능" })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "스타일 학습" })).not.toBeInTheDocument();
});

// Smoke test: with a valid session the app renders the style-learning view by default.
test("renders app and the research view by default with a session", () => {
  seedSession("member");
  mockApi();
  render(<App />);
  expect(screen.getByRole("heading", { name: "MABLOP" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "글 재료 수집" })).toBeInTheDocument();
});

test("hides the 관리 tab from members and shows it to admins", () => {
  seedSession("member");
  mockApi();
  const { unmount } = render(<App />);
  expect(screen.getByRole("button", { name: "마이페이지" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "관리" })).not.toBeInTheDocument();
  unmount();

  localStorage.clear();
  seedSession("admin");
  render(<App />);
  expect(screen.getByRole("button", { name: "관리" })).toBeInTheDocument();
});

// Baseline snapshot (task 1.3): the exact tab set each role sees today.
test("tab visibility snapshot: member and admin tab lists", () => {
  const names = () =>
    Array.from(screen.getByRole("navigation", { name: "주요 기능" }).querySelectorAll("button")).map(
      (b) => b.getAttribute("aria-label") ?? b.textContent,
    );
  seedSession("member");
  mockApi();
  const { unmount } = render(<App />);
  expect(names()).toEqual(["스타일 학습", "글 재료 수집", "초안 작성", "본문 디벨롭하기", "사용자의 목소리함", "마이페이지"]);
  unmount();

  localStorage.clear();
  seedSession("admin");
  render(<App />);
  expect(names()).toEqual(["관리", "Gemini key", "VOC 운영 게시판", "전체 비용"]);
});

// Task 7.2: role-based visibility, including URL hash attempts to reach another role's view.
test("admin never sees member tabs or member views, and lands on 관리", () => {
  seedSession("admin");
  mockApi();
  window.location.hash = "#research";
  render(<App />);
  const nav = screen.getByRole("navigation", { name: "주요 기능" });
  for (const name of ["스타일 학습", "글 재료 수집", "초안 작성", "본문 디벨롭하기", "사용자의 목소리함", "마이페이지"]) {
    expect(nav).not.toHaveTextContent(name);
  }
  expect(screen.queryByRole("heading", { name: "글 재료 수집" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "관리" })).toBeInTheDocument();
  window.location.hash = "";
});

test("member never sees admin tabs or admin views", () => {
  seedSession("member");
  mockApi();
  window.location.hash = "#admin-cost";
  render(<App />);
  const nav = screen.getByRole("navigation", { name: "주요 기능" });
  for (const name of ["Gemini key", "VOC 운영 게시판", "전체 비용"]) {
    expect(nav).not.toHaveTextContent(name);
  }
  expect(screen.queryByRole("heading", { name: "전체 비용" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "관리" })).not.toBeInTheDocument();
  window.location.hash = "";
});
