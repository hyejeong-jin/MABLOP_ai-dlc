// 본문 디벨롭하기 chat thread for one Draft (one Draft = one chat room; Req 6.1-6.9, 12.3, 12.4).
// The user's requests appear as right-aligned bubbles and 마블로브's replies on the left, like a chat
// assistant. The current body always sits in the latest 마블로브 message. New turns are sent with
// streaming (stream-chat-turn) or the synchronous send-chat-turn fallback; replies that arrive while
// the user watches are revealed with a typing effect. A provider error keeps the body and history and
// offers a retry that reuses the same clientTurnId (the server replays a turn it already completed).
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { ArrowUp, CircleAlert, RotateCcw } from "lucide-react";
import { activeOwnKey, newRequestId, ownKeyRequest, postJson, sendChatTurnStreaming } from "../api";
import type { ChatTurn, ChatTurnResponse, DraftSessionSnapshot, DraftSessionSummary, OwnKeyEntry, OwnKeyStatus } from "../api";
import { useTypewriter } from "./useTypewriter";

export const ASSISTANT_NAME = "마블로브";

export interface DraftChatProps {
  draftId: string;
  title?: string;
  onMarkdownChange?: (markdown: string) => void;
  /** Renders the current body card; `animate` is true right after a turn completes. */
  renderDocument?: (animate: boolean) => ReactNode;
  /** Shown under the first 마블로브 message (e.g. the 사용한 글 재료 panel). */
  intro?: ReactNode;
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

function Avatar() {
  return (
    <span className="chat-avatar" aria-hidden="true">
      M
    </span>
  );
}

function AssistantMessage({ text, animate, children }: { text: string; animate: boolean; children?: ReactNode }) {
  const [shown, typing] = useTypewriter(text, animate);
  return (
    <div className="chat-msg chat-msg-assistant">
      <Avatar />
      <div className="chat-msg-body">
        <span className="chat-name">{ASSISTANT_NAME}</span>
        <p className={typing ? "chat-text is-typing" : "chat-text"}>{shown}</p>
        {!typing && children}
      </div>
    </div>
  );
}

function UserMessage({ text, failed }: { text: string; failed?: boolean }) {
  return (
    <div className="chat-msg chat-msg-user">
      <p className="chat-bubble">{text}</p>
      {failed && <span className="meta chat-failed">전송 실패</span>}
    </div>
  );
}

export function DraftChat({ draftId, title, onMarkdownChange, renderDocument, intro }: DraftChatProps) {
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
  // Turn completed while the user was watching: its reply and the new body are typed out.
  const [freshTurnNo, setFreshTurnNo] = useState<number | null>(null);
  // Which model answers: the service default, or the member's own API key (마이페이지).
  const [ownKey, setOwnKey] = useState<OwnKeyEntry | null>(null);
  const [useOwn, setUseOwn] = useState(false);

  useEffect(() => {
    let alive = true;
    postJson<OwnKeyStatus>(ownKeyRequest.status())
      .then((s) => {
        if (!alive) return;
        const active = activeOwnKey(s);
        setOwnKey(active);
        setUseOwn(active !== null); // a member who connected a key wants that model by default
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  const aliveRef = useRef(true);
  const endRef = useRef<HTMLDivElement | null>(null);
  const markdownCb = useRef(onMarkdownChange);
  markdownCb.current = onMarkdownChange;

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  // Keep the newest message in view, as a chat app does.
  useLayoutEffect(() => {
    endRef.current?.scrollIntoView?.({ block: "end" });
  }, [turns.length, pending, sending]);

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
    if (res?.turn) {
      setTurns((cur) => mergeTurn(cur, res.turn));
      setFreshTurnNo(res.turn.turnNo);
    }
    if (typeof res?.markdown === "string" && res.markdown) markdownCb.current?.(res.markdown);
    setPending(null);
    setSendError("");
    setNotice(fallback ? "연결이 끊겨 저장된 완성본을 대신 불러왔어요." : "");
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
      const chosen = useOwn && ownKey ? { chatProvider: "own" } : {};
      const outcome = await sendChatTurnStreaming(
        { sessionId: sessionRef, message, clientTurnId, ...chosen },
        () =>
          postJson<ChatTurnResponse>({ action: "send-chat-turn", sessionId: sessionRef, message, clientTurnId, ...chosen }),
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
        setSendError(errorMessage(err, "마블로브가 답하지 못했습니다. 본문과 대화 기록은 그대로예요."));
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

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter sends, Shift+Enter adds a line; never send while an IME (Korean) is composing.
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  }

  const shownPreview = preview === null ? null : preview.split(MARKER)[0];
  const failedPending = pending && sendError && !sending ? pending : null;
  const lastTurnNo = turns.length > 0 ? turns[turns.length - 1].turnNo : null;
  const introText = title
    ? `'${title}' 초안이에요. 고치고 싶은 부분을 편하게 말씀해 주세요. 대화할수록 본문이 조금씩 나아져요.`
    : "초안이에요. 고치고 싶은 부분을 편하게 말씀해 주세요. 대화할수록 본문이 조금씩 나아져요.";

  return (
    <section className="chat-room" aria-label="본문 디벨롭하기 대화">
      <div className="chat-scroll">
        <div className="chat-thread">
          <AssistantMessage text={introText} animate={false}>
            {intro}
            {lastTurnNo === null && renderDocument?.(false)}
          </AssistantMessage>

          {loading && (
            <p className="meta chat-status" role="status">
              대화 기록을 불러오는 중...
            </p>
          )}
          {loadError && (
            <div className="callout callout-error" role="alert">
              <CircleAlert size={16} aria-hidden="true" />
              <p>{loadError}</p>
            </div>
          )}

          {(turns.length > 0 || pending) && (
            <ul className="chat-turns" aria-label="대화 기록">
              {turns.map((t) => (
                <li key={t.turnNo} data-turn-no={t.turnNo} className="chat-turn">
                  <UserMessage text={t.userMessage} />
                  <AssistantMessage text={t.assistantMessage} animate={t.turnNo === freshTurnNo}>
                    {t.turnNo === lastTurnNo && renderDocument?.(t.turnNo === freshTurnNo)}
                  </AssistantMessage>
                </li>
              ))}
              {pending && (
                <li data-pending="true" className="chat-turn">
                  <UserMessage text={pending.message} failed={!!failedPending} />
                  {sending && (
                    <div className="chat-msg chat-msg-assistant" role="status">
                      <Avatar />
                      <div className="chat-msg-body">
                        <span className="chat-name">{ASSISTANT_NAME}</span>
                        {shownPreview ? (
                          <p className="chat-text is-typing" aria-label="마블로브 응답 미리보기">{shownPreview}</p>
                        ) : (
                          <p className="chat-thinking">
                            <span className="sr-only">마블로브가 본문을 다듬고 있어요</span>
                            <i aria-hidden="true" />
                            <i aria-hidden="true" />
                            <i aria-hidden="true" />
                          </p>
                        )}
                      </div>
                    </div>
                  )}
                </li>
              )}
            </ul>
          )}

          {notice && (
            <p role="status" className="meta chat-status">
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
          <div ref={endRef} />
        </div>
      </div>

      <form
        className="chat-composer"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <textarea
          aria-label="수정 요청"
          value={input}
          rows={1}
          disabled={sending}
          placeholder="마블로브에게 수정 요청하기 (예: 도입부를 더 짧게 해 주세요)"
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKeyDown}
        />
        {ownKey && (
          <select
            className="chat-model"
            aria-label="답변 모델"
            value={useOwn ? "own" : "default"}
            disabled={sending}
            onChange={(e) => setUseOwn(e.target.value === "own")}
          >
            <option value="default">기본 모델</option>
            <option value="own">{ownKey.model}</option>
          </select>
        )}
        <button type="submit" className="chat-send" aria-label="보내기" disabled={sending || !input.trim()}>
          <ArrowUp size={18} aria-hidden="true" />
        </button>
      </form>
      <p className="chat-hint meta">Enter로 보내고, Shift+Enter로 줄을 바꿔요.</p>
    </section>
  );
}