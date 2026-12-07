// User page "내 정보" (Req 14, 19). Account, learning summary, password change,
// logout.
// Loads get-me and get-learning-status in parallel. A failure in one section
// never hides the others. Browser -> Lambda only; no form lib, no state manager.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { CircleAlert, Info, KeyRound, LogOut, User } from "lucide-react";

import { ApiRequestError, postJson } from "../api";
import { useAuth } from "../auth/AuthContext";
import { formatKst } from "../format";
import { ActivitySection } from "../components/ActivitySection";
import { UsageSection } from "../components/UsageSection";
import { OwnKeySection } from "../components/OwnKeySection";
import { CapsLockHint, useCapsLock } from "../components/CapsLock";

interface MeResponse {
  userId?: string;
  loginId: string;
  name: string;
  role?: string;
  status?: string;
  createdAt?: string;
}

interface LearningStatus {
  updatedAt?: string;
  processedPosts: number;
  chunks: number;
}

interface ChangePasswordResponse {
  token: string;
  expiresAt: string;
}

const MISMATCH_MESSAGE = "비밀번호가 일치하지 않습니다.";
const PASSWORD_CHANGED_MESSAGE = "비밀번호가 변경되었습니다.";
const NO_LEARNING_MESSAGE = "아직 학습한 글이 없습니다.";
const ME_ERROR_MESSAGE = "내 정보를 불러오지 못했습니다.";
const LEARNING_ERROR_MESSAGE = "학습 현황을 불러오지 못했습니다.";
const PASSWORD_ERROR_MESSAGE = "비밀번호를 변경하지 못했습니다. 잠시 후 다시 시도하세요.";
function messageOf(err: unknown, fallback: string): string {
  if (err instanceof ApiRequestError && err.message) return err.message;
  return fallback;
}

function Alert({ message }: { message: string }) {
  return (
    <div className="callout callout-error" role="alert">
      <CircleAlert size={16} aria-hidden="true" />
      <p>{message}</p>
    </div>
  );
}

export function ProfileView() {
  const { logout, replaceToken } = useAuth();
  const { caps, bind } = useCapsLock();

  const [me, setMe] = useState<MeResponse | null>(null);
  const [meError, setMeError] = useState<string | null>(null);
  const [learning, setLearning] = useState<LearningStatus | null>(null);
  const [learningError, setLearningError] = useState<string | null>(null);

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newPasswordConfirm, setNewPasswordConfirm] = useState("");
  const [changing, setChanging] = useState(false);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordSuccess, setPasswordSuccess] = useState<string | null>(null);

  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    postJson<MeResponse>({ action: "get-me" })
      .then((res) => {
        if (mountedRef.current) setMe(res);
      })
      .catch((err: unknown) => {
        if (mountedRef.current) setMeError(messageOf(err, ME_ERROR_MESSAGE));
      });
    postJson<LearningStatus>({ action: "get-learning-status" })
      .then((res) => {
        if (mountedRef.current) setLearning(res);
      })
      .catch((err: unknown) => {
        if (mountedRef.current) setLearningError(messageOf(err, LEARNING_ERROR_MESSAGE));
      });
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function onChangePassword(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (changing) return;
    setPasswordError(null);
    setPasswordSuccess(null);
    if (newPassword !== newPasswordConfirm) {
      setPasswordError(MISMATCH_MESSAGE);
      return;
    }
    setChanging(true);
    try {
      const res = await postJson<ChangePasswordResponse>({
        action: "change-password",
        currentPassword,
        newPassword,
      });
      replaceToken(res.token, res.expiresAt);
      if (!mountedRef.current) return;
      setCurrentPassword("");
      setNewPassword("");
      setNewPasswordConfirm("");
      setPasswordSuccess(PASSWORD_CHANGED_MESSAGE);
    } catch (err) {
      if (mountedRef.current) setPasswordError(messageOf(err, PASSWORD_ERROR_MESSAGE));
    } finally {
      if (mountedRef.current) setChanging(false);
    }
  }

  return (
    <div className="stack">
      <header>
        <h2 className="page-title">마이페이지</h2>
      </header>

      <section className="card" aria-labelledby="profile-account-title">
        <h3 className="section-title btn-with-icon" id="profile-account-title">
          <User size={16} aria-hidden="true" />
          계정
        </h3>
        {meError && <Alert message={meError} />}
        {!meError && me && (
          <dl className="info-list">
            <dt>이름</dt>
            <dd>{me.name}</dd>
            <dt>아이디</dt>
            <dd>{me.loginId}</dd>
          </dl>
        )}
      </section>

      <OwnKeySection />

      <section className="card" aria-labelledby="profile-learning-title">
        <h3 className="section-title" id="profile-learning-title">
          학습 요약
        </h3>
        {learningError && <Alert message={learningError} />}
        {!learningError && learning && learning.processedPosts === 0 && (
          <p className="meta">{NO_LEARNING_MESSAGE}</p>
        )}
        {!learningError && learning && learning.processedPosts > 0 && (
          <div className="result-meta">
            <p>학습한 글 {learning.processedPosts}개</p>
            <p>청크 {learning.chunks}개</p>
            {learning.updatedAt && <p>최근 학습 {formatKst(learning.updatedAt)}</p>}
          </div>
        )}
      </section>

      <section className="card" aria-labelledby="profile-password-title">
        <h3 className="section-title btn-with-icon" id="profile-password-title">
          <KeyRound size={16} aria-hidden="true" />
          비밀번호
        </h3>
        <form onSubmit={onChangePassword} className="stack" noValidate>
          <label className="field">
            현재 비밀번호
            <input
              type="password"
              name="currentPassword"
              {...bind}
              autoComplete="current-password"
              value={currentPassword}
              maxLength={128}
              required
              onChange={(e) => setCurrentPassword(e.target.value)}
            />
          </label>
          <label className="field">
            새 비밀번호
            <input
              type="password"
              name="newPassword"
              {...bind}
              autoComplete="new-password"
              value={newPassword}
              maxLength={128}
              required
              onChange={(e) => setNewPassword(e.target.value)}
            />
          </label>
          <label className="field">
            새 비밀번호 확인
            <input
              type="password"
              name="newPasswordConfirm"
              {...bind}
              autoComplete="new-password"
              value={newPasswordConfirm}
              maxLength={128}
              required
              onChange={(e) => setNewPasswordConfirm(e.target.value)}
            />
          </label>

          <CapsLockHint state={caps} />

          {passwordSuccess && (
            <div className="callout" role="status">
              <Info size={16} aria-hidden="true" />
              <p>{passwordSuccess}</p>
            </div>
          )}
          {passwordError && <Alert message={passwordError} />}

          <div>
            <button type="submit" className="btn-primary" disabled={changing}>
              {changing ? "처리 중..." : "비밀번호 변경"}
            </button>
          </div>
        </form>
      </section>

      <UsageSection />
      <ActivitySection />

      <div>
        <button type="button" className="btn-with-icon" onClick={logout}>
          <LogOut size={16} aria-hidden="true" />
          로그아웃
        </button>
      </div>
    </div>
  );
}
