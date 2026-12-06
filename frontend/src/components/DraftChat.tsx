// Draft_Session chat panel for the 본문 디벨롭하기 tab (Req 6.1-6.9, 12.3, 12.4).
// Shows the ordered user/assistant turns of the session attached to one Draft, sends new turns with
// streaming (stream-chat-turn) or the synchronous send-chat-turn fallback, and reports the latest
// saved Markdown to the parent. A provider error keeps the body and history and offers a retry that
// reuses the same clientTurnId (the server replays a turn it already completed).
import { useEffect, useRef, useState } from "react";
import { CircleAlert, Info, RotateCcw, Send } from "lucide-react";
import { newRequestId, postJson, sendChatTurnStreaming } from "../api";
import type { ChatTurn, ChatTurnResponse, DraftSessionSnapshot, DraftSessionSummary } from "../api";

export interface DraftChatProps {
  draftId: string;
  onMarkdownChange?: (markdown: string) => void;
}

interface PendingTurn {
  clientTurnId: string;
  message: string;
}

const MARKER = "---MARKDOWN---";

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

export function sortTurns(turns: ChatTurn[]): ChatTurn[] {
  return [...turns].sort((a, b) => a.turnNo - b.turnNo);
}

// Insert or replace a turn by turn number, keeping turn-number order.
export function mergeTurn(turns: ChatTurn[], turn: ChatTurn): ChatTurn[] {
  return sortTurns([...turns.filter((t) => t.turnNo !== turn.turnNo), turn]);
}

export function DraftChat({ draftId, onMarkdownChange }: DraftChatProps) {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [preview, setPreview] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [sendError, setSendError] = useState("");
  const [pending, setPending] = useState<PendingTurn | null>(null);

  const aliveRef = useRef(true);
  const markdownCb = useRef(onMarkdownChange);
  markdownCb.current = onMarkdownChange;

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  // Open the newest existing session of this draft, if any (a session is created on the first send).
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await postJson<{ sessions?: DraftSessionSummary[] }>({ action: "list-draft-sessions" });
        const found = (Array.isArray(list?.sessions) ? list.sessions : []).find((s) => s.draftId === draftId);
        if (found && !cancelled) {
          const snap = await postJson<DraftSessionSnapshot>({ action: "get-draft-session", sessionId: found.sessionId });
          if (cancelled) return;
          setSessionId(found.sessionId);
          setTurns(sortTurns(Array.isArray(snap?.turns) ? snap.turns : []));
          if (typeof snap?.markdown === "string" && snap.markdown && (snap.turns?.length ?? 0) > 0) {
            markdownCb.current?.(snap.markdown);
          }
        }
      } catch (err) {
        if (!cancelled) setLoadError(errorMessage(err, "대화 기록을 불러오지 못했습니다."));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [draftId]);

  function applyCompleted(res: ChatTurnResponse, fallback: boolean) {
    if (!aliveRef.current) return;
    if (res?.turn) setTurns((cur) => mergeTurn(cur, res.turn));
    if (typeof res?.markdown === "string" && res.markdown) markdownCb.current?.(res.markdown);
    setPending(null);
    setSendError("");
    setNotice(fallback ? "스트리밍이 끊겨 저장된 완성본을 대신 불러왔어요." : "");
  }

  async function run(message: string, clientTurnId: string) {
    setSending(true);
    setPreview(null);
    setNotice("");
    setSendError("");
    setPending({ clientTurnId, message });
    let sid = sessionId;
    try {
      if (!sid) {
        const created = await postJson<DraftSessionSnapshot>({ action: "create-draft-session", draftId });
        sid = created.session.sessionId;
        if (aliveRef.current) setSessionId(sid);
      }
      const sessionRef = sid;
      const outcome = await sendChatTurnStreaming(
        { sessionId: sessionRef, message, clientTurnId },
        () =>
          postJson<ChatTurnResponse>({ action: "send-chat-turn", sessionId: sessionRef, message, clientTurnId }),
        {
          onDelta: (text) => {
            if (!aliveRef.current) return;
            setPreview((cur) => (cur ?? "") + text);
          },
        },
      );
      if (outcome.kind === "completed") {
        applyCompleted(outcome.result, outcome.status === "completed_with_fallback");
        return;
      }
      // Interrupted: a completed turn may already be saved. Ask for it before reporting an error.
      try {
        const resumed = await postJson<ChatTurnResponse>({
          action: "resume-chat-turn",
          sessionId: sessionRef,
          clientTurnId,
        });
        applyCompleted(resumed, true);
      } catch {
        if (aliveRef.current) {
          setSendError(
            outcome.retryable
              ? "응답이 중간에 끊겼습니다. 본문과 대화 기록은 그대로예요. 다시 시도하세요."
              : "응답을 받지 못했습니다. 본문과 대화 기록은 그대로예요.",
          );
          if (!outcome.retryable) setPending(null);
        }
      }
    } catch (err) {
      if (aliveRef.current) {
        setSendError(errorMessage(err, "챗봇 응답을 생성하지 못했습니다. 본문과 대화 기록은 그대로예요."));
      }
    } finally {
      if (aliveRef.current) {
        setSending(false);
        setPreview(null);
      }
    }
  }

  function submit() {
    const message = input.trim();
    if (!message || sending) return;
    setInput("");
    void run(message, newRequestId());
  }

  function retry() {
    if (!pending || sending) return;
    void run(pending.message, pending.clientTurnId);
  }

  const shownPreview = preview === null ? null : preview.replace(MARKER, "\n");
  const failedPending = pending && sendError && !sending ? pending : null;

  return (
    <section className="page-section" aria-label="본문 디벨롭하기 대화">
      <h3 className="section-title">대화로 본문 다듬기</h3>

      {loading && (
        <p className="meta" role="status">
          대화 기록을 불러오는 중...
        </p>
      )}
      {loadError && (
        <div className="callout callout-error" role="alert">
          <CircleAlert size={16} aria-hidden="true" />
          <p>{loadError}</p>
        </div>
      )}

      {turns.length === 0 && !loading && !pending && <p className="meta">아직 대화가 없습니다. 수정하고 싶은 점을 적어 보세요.</p>}

      {(turns.length > 0 || pending) && (
        <ol className="stack" aria-label="대화 기록">
          {turns.map((t) => (
            <li key={t.turnNo} data-turn-no={t.turnNo}>
              <p>
                <strong>나</strong> <span>{t.userMessage}</span>
              </p>
              <p>
                <strong>챗봇</strong> <span>{t.assistantMessage}</span>
              </p>
            </li>
          ))}
          {pending && (
            <li data-pending="true">
              <p>
                <strong>나</strong> <span>{pending.message}</span>
              </p>
              {failedPending && <p className="meta">전송 실패</p>}
            </li>
          )}
        </ol>
      )}

      {sending && (
        <div className="callout" role="status">
          <Info size={16} aria-hidden="true" />
          <p>{shownPreview === null ? "응답을 기다리는 중..." : "응답을 받는 중..."}</p>
        </div>
      )}
      {shownPreview !== null && shownPreview !== "" && (
        <pre className="draft-output" aria-label="챗봇 응답 미리보기">
          {shownPreview}
        </pre>
      )}
      {notice && (
        <p role="status" className="meta">
          {notice}
        </p>
      )}
      {sendError && (
        <div className="callout callout-error" role="alert">
          <CircleAlert size={16} aria-hidden="true" />
          <p>{sendError}</p>
          {failedPending && (
            <button type="button" className="btn-sm btn-with-icon" onClick={retry}>
              <RotateCcw size={14} aria-hidden="true" />
              다시 시도
            </button>
          )}
        </div>
      )}

      <div>
        <label htmlFor="draft-chat-input">수정 요청</label>
        <textarea
          id="draft-chat-input"
          value={input}
          rows={3}
          disabled={sending}
          onChange={(e) => setInput(e.target.value)}
        />
        <button
          type="button"
          className="btn-with-icon"
          disabled={sending || !input.trim()}
          onClick={submit}
        >
          <Send size={14} aria-hidden="true" />
          보내기
        </button>
      </div>
    </section>
  );
}
