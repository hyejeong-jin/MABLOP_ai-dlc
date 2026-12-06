import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ResearchProgress, deriveStepStates } from "./ResearchProgress";

describe("deriveStepStates", () => {
  it("never marks a step done without a confirmed stage", () => {
    expect(deriveStepStates({ running: true })).toEqual(["pending", "pending", "pending", "pending", "pending"]);
  });
  it("marks earlier steps done and the confirmed step current while running", () => {
    expect(deriveStepStates({ running: true, stage: "collecting_sources" })).toEqual([
      "done", "done", "current", "pending", "pending",
    ]);
  });
  it("completes through the saving stage on terminal completed", () => {
    expect(deriveStepStates({ running: false, stage: "saving", terminalStatus: "completed" })).toEqual([
      "done", "done", "done", "done", "done",
    ]);
  });
  it("does not complete unreached stages on budget exhaustion", () => {
    expect(deriveStepStates({ running: false, stage: "searching", terminalStatus: "budget_exhausted" })).toEqual([
      "done", "done", "pending", "pending", "pending",
    ]);
  });
  it("marks the last confirmed stage as interrupted on failure", () => {
    expect(deriveStepStates({ running: false, stage: "summarizing", failed: true })).toEqual([
      "done", "done", "done", "failed", "pending",
    ]);
  });
});

describe("ResearchProgress", () => {
  it("shows five steps and a fallback note when no events arrived", () => {
    render(<ResearchProgress running />);
    for (const label of ["준비", "검색", "출처 수집", "요약", "저장"]) expect(screen.getByText(label)).toBeTruthy();
    expect(screen.getByText(/단계별 상태는 아직 확인되지 않았어요/)).toBeTruthy();
    expect(screen.queryByText("완료")).toBeNull();
  });
  it("shows a retryable error with the last confirmed stage", () => {
    const retry = vi.fn();
    render(<ResearchProgress running={false} stage="searching" errorMessage="연결이 끊겼어요." onRetry={retry} />);
    expect(screen.getByTestId("progress-failure").textContent).toContain("마지막으로 확인된 단계: 검색");
    screen.getByRole("button", { name: "다시 시도" }).click();
    expect(retry).toHaveBeenCalled();
  });
  it("shows terminal status, source count and usage", () => {
    render(
      <ResearchProgress running={false} stage="saving" terminalStatus="partial" sourceCount={3} usage={{ requests: 4, searchCalls: 1, outputTokens: 50 }} />,
    );
    expect(screen.getByText(/종료 상태: 부분 결과 · 출처 3개 · 요청 4회, 검색 1회, 출력 토큰 50/)).toBeTruthy();
  });
});
