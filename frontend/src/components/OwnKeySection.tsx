// 마이페이지 "내 API key": connect a Claude / ChatGPT / Gemini API key and pick the model that
// 초안 작성 and 본문 디벨롭하기 use. The key goes to the server once and is never shown again.
import { useEffect, useState, type FormEvent } from "react";
import { CircleAlert, KeyRound, Trash2 } from "lucide-react";
import {
  ApiRequestError,
  OWN_PROVIDER_LABEL,
  ownKeyRequest,
  postJson,
  type OwnKeyStatus,
  type OwnProvider,
} from "../api";
import { formatKst } from "../format";
import { useAuth } from "../auth/AuthContext";

const KEY_PLACEHOLDER: Record<OwnProvider, string> = {
  anthropic: "sk-ant-로 시작하는 key",
  openai: "sk-로 시작하는 key",
  google: "AIza 또는 AQ.로 시작하는 key",
};

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiRequestError && err.message ? err.message : fallback;
}

export function OwnKeySection() {
  const { user } = useAuth();
  if (user?.role !== "member") return null; // admins have no member workspace
  return <OwnKeyPanel />;
}

function OwnKeyPanel() {
  const [status, setStatus] = useState<OwnKeyStatus | null>(null);
  const [models, setModels] = useState<Partial<Record<OwnProvider, string[]>>>({});
  const [provider, setProvider] = useState<OwnProvider>("anthropic");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirming, setConfirming] = useState<OwnProvider | null>(null);

  useEffect(() => {
    postJson<OwnKeyStatus>(ownKeyRequest.status())
      .then((s) => setStatus(s))
      .catch((err) => setError(errorMessage(err, "내 API key 상태를 불러오지 못했어요.")));
  }, []);

  async function loadModels(p: OwnProvider) {
    if (models[p]) return;
    try {
      const res = await postJson<{ models: string[] }>(ownKeyRequest.models(p));
      setModels((cur) => ({ ...cur, [p]: res.models }));
    } catch (err) {
      setError(errorMessage(err, "모델 목록을 불러오지 못했어요."));
    }
  }

  async function connect(e: FormEvent) {
    e.preventDefault();
    if (!apiKey.trim() || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await postJson<OwnKeyStatus>(ownKeyRequest.register(provider, apiKey.trim()));
      setStatus(res);
      if (res.models) setModels((cur) => ({ ...cur, [provider]: res.models }));
      setApiKey("");
      setNotice(`${OWN_PROVIDER_LABEL[provider]} key를 연결했어요. 아래에서 사용할 모델을 고르세요.`);
    } catch (err) {
      setError(errorMessage(err, "API key를 연결하지 못했어요."));
    } finally {
      setBusy(false);
    }
  }

  async function choose(p: OwnProvider, model?: string) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      setStatus(await postJson<OwnKeyStatus>(ownKeyRequest.select(p, model)));
      setNotice(model ? `모델을 ${model}(으)로 바꿨어요.` : `${OWN_PROVIDER_LABEL[p]}를 사용해요.`);
    } catch (err) {
      setError(errorMessage(err, "선택을 저장하지 못했어요."));
    } finally {
      setBusy(false);
    }
  }

  async function remove(p: OwnProvider) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      setStatus(await postJson<OwnKeyStatus>(ownKeyRequest.remove(p)));
      setConfirming(null);
      setNotice(`${OWN_PROVIDER_LABEL[p]} key를 삭제했어요.`);
    } catch (err) {
      setError(errorMessage(err, "API key를 삭제하지 못했어요."));
    } finally {
      setBusy(false);
    }
  }

  const entries = status?.providers ?? [];

  return (
    <section className="card" aria-labelledby="profile-ownkey-title">
      <h3 className="section-title btn-with-icon" id="profile-ownkey-title">
        <KeyRound size={16} aria-hidden="true" />
        내 API key로 원하는 모델 쓰기
      </h3>
      <p className="field-hint">
        Claude, ChatGPT, Gemini의 API key를 연결하면 초안 작성과 본문 디벨롭하기에서 내가 고른 모델(예: Claude Opus)로
        글을 써요. 사용 요금은 내 API 계정에 청구돼요. Claude Pro·ChatGPT Plus 같은 구독과 API key는 별개라서, 각 서비스의
        개발자 콘솔에서 key를 따로 만들어야 해요.
      </p>

      {entries.length > 0 && (
        <ul className="ownkey-list" aria-label="연결한 API key">
          {entries.map((entry) => {
            const options = models[entry.provider];
            return (
              <li key={entry.provider} className="ownkey-row">
                <div className="ownkey-main">
                  <p className="ownkey-name">
                    {entry.label}
                    {entry.active && <span className="badge badge-active">사용 중</span>}
                  </p>
                  <p className="meta">
                    key {entry.keyHint} · 연결 {formatKst(entry.updatedAt)}
                    {entry.lastUsedAt ? ` · 마지막 사용 ${formatKst(entry.lastUsedAt)}` : ""}
                  </p>
                </div>
                <label className="field ownkey-model">
                  모델
                  <select
                    value={entry.model}
                    disabled={busy}
                    onFocus={() => void loadModels(entry.provider)}
                    onChange={(e) => void choose(entry.provider, e.target.value)}
                  >
                    {!(options ?? []).includes(entry.model) && <option value={entry.model}>{entry.model}</option>}
                    {(options ?? []).map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="ownkey-actions">
                  {!entry.active && (
                    <button type="button" className="btn-sm" disabled={busy} onClick={() => void choose(entry.provider)}>
                      이걸로 쓰기
                    </button>
                  )}
                  {confirming === entry.provider ? (
                    <>
                      <button type="button" className="btn-sm" disabled={busy} onClick={() => void remove(entry.provider)}>
                        삭제 확인
                      </button>
                      <button type="button" className="btn-sm" disabled={busy} onClick={() => setConfirming(null)}>
                        취소
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="btn-sm btn-with-icon"
                      disabled={busy}
                      aria-label={`${entry.label} key 삭제`}
                      onClick={() => setConfirming(entry.provider)}
                    >
                      <Trash2 size={14} aria-hidden="true" />
                      삭제
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <form className="ownkey-form" onSubmit={connect}>
        <label className="field">
          서비스
          <select value={provider} disabled={busy} onChange={(e) => setProvider(e.target.value as OwnProvider)}>
            {(Object.keys(OWN_PROVIDER_LABEL) as OwnProvider[]).map((p) => (
              <option key={p} value={p}>
                {OWN_PROVIDER_LABEL[p]}
              </option>
            ))}
          </select>
        </label>
        <label className="field ownkey-key">
          API key
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={apiKey}
            placeholder={KEY_PLACEHOLDER[provider]}
            disabled={busy}
            onChange={(e) => setApiKey(e.target.value)}
          />
        </label>
        <button type="submit" className="btn-primary" disabled={busy || !apiKey.trim()}>
          {busy ? "확인 중..." : entries.some((e) => e.provider === provider) ? "key 교체" : "연결하기"}
        </button>
      </form>
      <p className="field-hint">key는 서버의 암호화 저장소에만 보관되고 화면에는 앞뒤 몇 글자만 보여요. 연결할 때 실제로 쓸 수 있는 key인지 확인해요.</p>

      {notice && (
        <p className="meta" role="status">
          {notice}
        </p>
      )}
      {error && (
        <div className="callout callout-error" role="alert">
          <CircleAlert size={16} aria-hidden="true" />
          <p>{error}</p>
        </div>
      )}
    </section>
  );
}