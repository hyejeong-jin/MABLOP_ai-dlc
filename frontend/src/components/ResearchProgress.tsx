// 글 재료 수집 진행 표시. 이벤트가 없으면 확인된 사실만 보여 주고, 끝나지 않은 단계를 완료로 표시하지 않는다.
import type { ResearchUsage } from "../api";

export const PROGRESS_STEPS = [
  { key: "preparing", label: "준비" },
  { key: "searching", label: "검색" },
  { key: "collecting_sources", label: "출처 수집" },
  { key: "summarizing", label: "요약" },
  { key: "saving", label: "저장" },
] as const;

export type StepState = "done" | "current" | "pending" | "failed";

const TERMINAL_TEXT: Record<string, string> = {
  completed: "완료",
  partial: "부분 결과",
  budget_exhausted: "예산 소진",
  failed: "실패",
};

export interface ProgressInput {
  running: boolean;
  /** 서버가 확인한 마지막 단계. 없으면 확인된 단계가 없는 것으로 본다. */
  stage?: string | null;
  terminalStatus?: string | null;
  failed?: boolean;
}

/** Pure, deterministic step states. Without a confirmed stage nothing is ever "done". */
export function deriveStepStates({ running, stage, terminalStatus, failed }: ProgressInput): StepState[] {
  const idx = PROGRESS_STEPS.findIndex((s) => s.key === stage);
  const terminal = terminalStatus ?? null;
  return PROGRESS_STEPS.map((_, i) => {
    if (idx < 0) return "pending";
    if (terminal === "completed" || terminal === "partial" || terminal === "budget_exhausted") {
      // 마지막으로 확인된 단계까지만 완료로 본다.
      return i <= idx ? "done" : "pending";
    }
    if (terminal === "failed" || failed) return i < idx ? "done" : i === idx ? "failed" : "pending";
    if (i < idx) return "done";
    if (i === idx) return running ? "current" : "pending";
    return "pending";
  });
}

const STATE_TEXT: Record<StepState, string> = {
  done: "완료",
  current: "진행 중",
  pending: "대기",
  failed: "중단됨",
};

interface Props extends ProgressInput {
  errorMessage?: string | null;
  retryable?: boolean;
  onRetry?: () => void;
  sourceCount?: number;
  usage?: ResearchUsage;
}

export function ResearchProgress(props: Props) {
  const { running, stage, terminalStatus, errorMessage, retryable, onRetry, sourceCount, usage } = props;
  const failed = props.failed || !!errorMessage;
  const states = deriveStepStates({ running, stage, terminalStatus, failed });
  const lastIdx = PROGRESS_STEPS.findIndex((s) => s.key === stage);
  const lastLabel = lastIdx >= 0 ? PROGRESS_STEPS[lastIdx].label : null;
  const unknownWhileRunning = running && lastIdx < 0;
  return (
    <section className="research-card research-progress" aria-label="진행 단계">
      <ol className="research-steps">
        {PROGRESS_STEPS.map((step, i) => (
          <li key={step.key} data-state={states[i]} aria-current={states[i] === "current" ? "step" : undefined}>
            <span>{step.label}</span> <span className="source-meta">{STATE_TEXT[states[i]]}</span>
          </li>
        ))}
      </ol>
      {unknownWhileRunning && <p className="source-meta">진행 중이에요. 단계별 상태는 아직 확인되지 않았어요.</p>}
      {failed && (
        <div data-testid="progress-failure">
          <p>
            {lastLabel ? `마지막으로 확인된 단계: ${lastLabel}.` : "확인된 단계가 없어요."}{" "}
            {errorMessage ?? "수집이 중단됐어요."}
            {retryable !== false ? " 다시 시도할 수 있어요." : ""}
          </p>
          {retryable !== false && onRetry && (
            <button type="button" className="btn-sm" onClick={onRetry}>다시 시도</button>
          )}
        </div>
      )}
      {terminalStatus && (
        <p className="source-meta">
          종료 상태: {TERMINAL_TEXT[terminalStatus] ?? terminalStatus}
          {typeof sourceCount === "number" ? ` · 출처 ${sourceCount}개` : ""}
          {usage ? ` · 요청 ${usage.requests ?? 0}회, 검색 ${usage.searchCalls ?? 0}회, 출력 토큰 ${usage.outputTokens ?? 0}` : ""}
        </p>
      )}
    </section>
  );
}
