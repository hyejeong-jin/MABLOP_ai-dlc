// Drafting view (task 11.4). Title/outline/notes + image attach (opt. per-image desc).
// Design Principle 2: browser -> S3 direct (presigned PUT), only S3 keys to the Lambda
// (Req 3.1, 6.1). Resize/compress + 10-image cap via images.ts (Req 7.3, 7.4).
// Browser never ships bytes to the Lambda; NO Bedrock/AWS SDK (Req 6.1). YAGNI: local state.
import { useEffect, useState } from "react";
import { CircleAlert, Check, Copy, Download, Info, Sparkles } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { postJson, ApiRequestError } from "../api";
import type {
  DraftResponse,
  DraftTier,
  DraftProvider,
  GetUsageResponse,
  ResearchRunSummary,
  ResearchSummaryData,
} from "../api";
import { formatKstDateTime } from "../format";
import { GrantSelect } from "../grants/GrantSelect";
import { useGrants } from "../grants/useGrants";
import { capImages, resizeImage, MAX_IMAGES } from "../images";

// one attached image + its optional user description (cost-0 caption path, Req 3.4).
interface Attached {
  file: File;
  description: string;
}

// issue-presigned-urls response (design: Interfaces).
interface PresignUpload {
  key: string;
  url: string;
  method: string;
}
interface PresignResponse {
  uploads: PresignUpload[];
}

// Tier labels are text, so the tier is never shown by color alone.
const TIER_LABEL: Record<DraftTier, string> = {
  quality: "고품질 초안",
  lite: "저품질 초안",
};

// onDraftCreated hands the new draftId to App so the Results tab can focus it (Req 23.5).
export interface DraftingViewProps {
  onDraftCreated?: (draftId: string) => void;
  initialResearchRunId?: string | null; // preselects a research run (글 재료)
}

export function DraftingView({ onDraftCreated, initialResearchRunId = null }: DraftingViewProps = {}) {
  const grants = useGrants();
  const { user } = useAuth();
  const isMember = user?.role === "member";
  const [title, setTitle] = useState("");
  const [outline, setOutline] = useState("");
  const [notes, setNotes] = useState("");
  const [images, setImages] = useState<Attached[]>([]);
  const [loading, setLoading] = useState(false);
  const [stage, setStage] = useState("");
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [markdown, setMarkdown] = useState<string | undefined>(undefined);
  const [generalStyle, setGeneralStyle] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);
  const [copied, setCopied] = useState(false);
  const [researchRuns, setResearchRuns] = useState<ResearchRunSummary[]>([]);
  const [researchRunId, setResearchRunId] = useState<string>(initialResearchRunId ?? "");
  const [materialText, setMaterialText] = useState("");
  const [materialDetail, setMaterialDetail] = useState<{
    runId: string;
    run?: ResearchRunSummary;
    summary?: ResearchSummaryData;
  } | null>(null);
  const [provenanceCount, setProvenanceCount] = useState(0);
  const [draftTier, setDraftTier] = useState<DraftTier | undefined>(undefined);
  // Lite drafts left this month; null until get-usage answers (or when it fails).
  // Lite drafts left this month; null until get-usage answers (or when it fails).
  const [liteRemaining, setLiteRemaining] = useState<number | null>(null);
  const [draftProvider, setDraftProvider] = useState<DraftProvider>("bedrock");
  const [providerUsed, setProviderUsed] = useState<DraftProvider | undefined>(undefined);

  useEffect(() => {
    if (initialResearchRunId) setResearchRunId(initialResearchRunId);
  }, [initialResearchRunId]);

  // A member with at least one usable Grant sends it by default: the first owned Grant is
  // selected once the list loads. A manual choice (already set) is never overwritten.
  useEffect(() => {
    if (grants.enabled && !grants.loading && grants.selectedId === null && grants.options.length > 0) {
      grants.select(grants.options[0].id);
    }
  }, [grants.enabled, grants.loading, grants.selectedId, grants.options, grants.select]);

  // A member with no Grant writes lite drafts; ask for this month's remaining count.
  const memberWithoutGrant = grants.enabled && !grants.loading && grants.options.length === 0;
  useEffect(() => {
    if (!memberWithoutGrant) return undefined;
    let alive = true;
    postJson<GetUsageResponse>({ action: "get-usage" })
      .then((res) => {
        if (alive && res?.liteDrafts) {
          setLiteRemaining(Math.max(0, res.liteDrafts.limit - res.liteDrafts.used));
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [memberWithoutGrant]);

  // 글 재료 candidates: loaded only once the section is opened (or a run is preselected),
  // best-effort; failures only leave the optional section empty.
  const [materialOpen, setMaterialOpen] = useState(false);
  const loadMaterial = materialOpen || !!initialResearchRunId;
  useEffect(() => {
    if (!loadMaterial) return;
    let alive = true;
    // postJson called directly (same payload as listResearchRuns in api.ts)
    postJson<{ runs?: ResearchRunSummary[] }>({ action: "list-research-runs", limit: 20 })
      .then((res) => {
        if (alive && Array.isArray(res?.runs)) setResearchRuns(res.runs);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [loadMaterial]);

  // Read-only preview of the chosen 글 재료 (best-effort; the select stays usable on failure).
  useEffect(() => {
    if (!researchRunId) {
      setMaterialDetail(null);
      return;
    }
    let alive = true;
    postJson<{ run?: ResearchRunSummary; summary?: ResearchSummaryData }>({
      action: "get-research-run",
      runId: researchRunId,
    })
      .then((res) => {
        if (alive && res && typeof res === "object") {
          setMaterialDetail({ runId: researchRunId, run: res.run, summary: res.summary });
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [researchRunId]);

  useEffect(() => {
    if (!loading) {
      setElapsedSeconds(0);
      return;
    }
    const started = Date.now();
    const timer = window.setInterval(
      () => setElapsedSeconds(Math.floor((Date.now() - started) / 1000)),
      1000,
    );
    return () => window.clearInterval(timer);
  }, [loading]);

  // Native input + drop zone. Ignore non-images and cap at 10 (Req 7.4).
  function addFiles(files: File[]) {
    const picked = files
      .filter((file) => file.type.startsWith("image/"))
      .map((file) => ({ file, description: "" }));
    setImages((cur) => capImages([...cur, ...picked]));
  }

  function onFiles(e: React.ChangeEvent<HTMLInputElement>) {
    addFiles(Array.from(e.target.files ?? []));
    e.target.value = "";
  }

  function onDrop(e: React.DragEvent<HTMLDivElement>) {
    e.preventDefault();
    addFiles(Array.from(e.dataTransfer.files));
  }

  function setDescription(i: number, description: string) {
    setImages((cur) => cur.map((a, j) => (j === i ? { ...a, description } : a)));
  }

  function removeImage(i: number) {
    setImages((cur) => cur.filter((_, j) => j !== i));
  }

  async function copyDraft(text: string) {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  }

  function downloadDraft(text: string) {
    const blob = new Blob([text], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "mablop-draft.md";
    link.click();
    URL.revokeObjectURL(url);
  }

  // Upload flow: resize -> presign -> PUT bytes to S3 -> analyze -> generate.
  // Only keys ever reach the Lambda (Design Principle 2 / Req 3.1, 6.1).
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true);
    setStage("준비 중...");
    setError(undefined);
    setMarkdown(undefined);
    setGeneralStyle(false);
    setProvenanceCount(0);
    setDraftTier(undefined);
    setProviderUsed(undefined);
    try {
      const capped = capImages(images); // defensive re-cap (Req 7.4)
      let imageKeys: string[] = [];

      if (capped.length) {
        setStage(`이미지 ${capped.length}장 압축 및 업로드 중...`);
        // 1. compress each image client-side (Req 7.3).
        const blobs = await Promise.all(capped.map((a) => resizeImage(a.file)));

        // 2. ask the backend for presigned PUT urls (keys live under images/).
        const presign = await postJson<PresignResponse>(
          {
            action: "issue-presigned-urls",
            files: blobs.map((b, i) => ({
              filename: capped[i].file.name,
              contentType: b.type || "image/jpeg",
              size: b.size,
            })),
          },
        );

        // 3. PUT bytes straight to S3 -- raw fetch, bypassing api.ts (never to Lambda).
        await Promise.all(
          presign.uploads.map((u, i) =>
            fetch(u.url, {
              method: u.method || "PUT",
              headers: { "Content-Type": blobs[i].type || "image/jpeg" },
              body: blobs[i],
            }),
          ),
        );

        imageKeys = presign.uploads.map((u) => u.key);

        setStage("이미지 맥락 분석 중... (이미지 수에 따라 수분 걸릴 수 있습니다)");
        // 4. analyze-images: send keys (+ optional user description for cost-0 skip).
        await postJson(
          grants.withGrant({
            action: "analyze-images",
            images: presign.uploads.map((u, i) => {
              const desc = capped[i].description.trim();
              return desc ? { key: u.key, description: desc } : { key: u.key };
            }),
          }),
        );
      }

      setStage("내 문체로 초안을 쓰는 중... (자료 검색, 문체 분석, 본문 생성 순서로 진행합니다)");
      // 5. generate-draft: keys only, synchronous return.
      const draft = await postJson<DraftResponse>(
        grants.withGrant({
          action: "generate-draft",
          title,
          outline,
          notes,
          imageKeys,
          ...(isMember && draftProvider === "gemini" ? { draftProvider: "gemini" } : {}),
          // research inputs are added only when selected (request is unchanged otherwise)
          ...(researchRunId ? { researchRunId } : {}),
          // pasted material (e.g. the copied Google AI overview) is sent only when filled in
          ...(materialText.trim() ? { materialText: materialText.trim() } : {}),
        }),
      );
      setProvenanceCount(draft.provenance?.sources?.length ?? 0);
      setMarkdown(draft.markdown);
      setGeneralStyle(draft.generalStyle === true);
      setDraftTier(draft.tier);
      setProviderUsed(draft.provider ?? (draftProvider === "gemini" ? "gemini" : "bedrock"));
      if (typeof draft.liteRemaining === "number") setLiteRemaining(draft.liteRemaining);
      onDraftCreated?.(draft.draftId);
    } catch (err) {
      // 403 forbidden: grant options are reloaded; show the backend message.
      if (grants.handleGrantError(err)) {
        setError(err instanceof ApiRequestError ? err.message : String(err));
        return;
      }
      // 429 quota_exceeded: this month's lite drafts are used up. Show the server text as is.
      if (err instanceof ApiRequestError && err.code === "quota_exceeded") {
        setLiteRemaining(0);
        setError(err.message);
        return;
      }
      const msg =
        err instanceof ApiRequestError
          ? err.code === "gemini_key_unavailable" || err.code === "gemini_not_configured"
            ? "Gemini 키가 아직 설정되지 않았어요. Bedrock을 선택하거나 운영자에게 문의해 주세요."
            : err.code === "gemini_policy_denied" || err.code === "provider_policy_denied"
              ? "Gemini 사용 정책을 통과하지 못했어요. Bedrock을 선택하거나 운영자에게 문의해 주세요."
              : `${err.code}: ${err.message}`
          : String(err);
      setError(msg);
    } finally {
      setLoading(false);
      setStage("");
    }
  }

  return (
    <section>
      <h2 className="page-title">초안 작성</h2>
      <p className="page-lead">제목과 개요, 메모를 적고 사진을 붙이면 학습한 문체로 초안을 만들어요. 2~5분쯤 걸립니다.</p>

      <form className="stack" onSubmit={submit}>
        <GrantSelect grants={grants} />
        {isMember && (
          <fieldset aria-label="초안 provider">
            <legend>초안 provider</legend>
            <label className="field">
              사용할 provider
              <select value={draftProvider} onChange={(e) => setDraftProvider(e.target.value as DraftProvider)} disabled={loading}>
                <option value="bedrock">Bedrock (기본)</option>
                <option value="gemini">Gemini</option>
              </select>
            </label>
            <p className="field-hint">Gemini를 선택하면 서버에 보관된 관리자 키와 정책을 확인한 뒤 초안을 생성해요. 키가 없거나 정책상 사용할 수 없으면 명확한 오류를 표시합니다.</p>
          </fieldset>
        )}
        <div className="field-group">
          <label className="field">
            제목
            <input value={title} onChange={(e) => setTitle(e.target.value)} aria-describedby="hint-title" />
          </label>
          <p id="hint-title" className="field-hint">블로그 포스트 제목을 작성해주세요.</p>
        </div>
        <div className="field-group">
          <label className="field">
            개요
            <textarea value={outline} onChange={(e) => setOutline(e.target.value)} aria-describedby="hint-outline" />
          </label>
          <p id="hint-outline" className="field-hint">어떤 내용을 작성할지 글의 개요를 개괄적으로 작성해주세요.</p>
        </div>
        <div className="field-group">
          <label className="field">
            메모
            <textarea value={notes} onChange={(e) => setNotes(e.target.value)} aria-describedby="hint-notes" />
          </label>
          <p id="hint-notes" className="field-hint">글을 어떻게 써내려갈지 방향성과 말투 등을 작성해주세요. 작성자 관점에서 AI에게 요청할 사항을 입력해도 됩니다.</p>
        </div>

        <fieldset>
          <legend>글 재료 (선택)</legend>
          <p className="field-hint">말투는 학습한 내 글에서, 정보는 글 재료에서 가져와요. 재료를 고르지 않아도 초안은 만들어져요.</p>
          {!loadMaterial && (
            <button type="button" className="btn-sm" onClick={() => setMaterialOpen(true)}>
              글 재료 선택하기
            </button>
          )}
          <label className="field">
            수집한 정보
            <select value={researchRunId} onChange={(e) => setResearchRunId(e.target.value)}>
              <option value="">선택 안 함</option>
              {researchRuns.map((r) => (
                <option key={r.runId} value={r.runId}>
                  {materialLabel(r)}
                </option>
              ))}
              {researchRunId && !researchRuns.some((r) => r.runId === researchRunId) && (
                <option value={researchRunId}>
                  {materialDetail?.runId === researchRunId && materialDetail.run
                    ? materialLabel({
                        ...materialDetail.run,
                        keyword: materialDetail.run.keyword ?? materialDetail.summary?.keyword,
                      })
                    : `선택한 글 재료 (${researchRunId})`}
                </option>
              )}
            </select>
          </label>
          {materialDetail && materialDetail.runId === researchRunId && materialDetail.summary && (
            <MaterialPreview summary={materialDetail.summary} />
          )}
          <label className="field">
            붙여넣을 재료 (선택)
            <textarea
              aria-describedby="hint-material"
              maxLength={8000}
              value={materialText}
              onChange={(e) => setMaterialText(e.target.value)}
              placeholder="구글 AI 개요나 참고 글을 복사해서 붙여넣으세요."
            />
          </label>
          <p id="hint-material" className="field-hint">붙여넣은 내용은 정보 재료로만 쓰이고, 말투 학습에는 쓰이지 않아요. 최대 8,000자.</p>
        </fieldset>

        <fieldset>
          <legend>포스트에 삽입할 대표 이미지 첨부 (최대 {MAX_IMAGES}장)</legend>
          <p className="field-hint mono" aria-live="polite">선택된 이미지: {images.length}/{MAX_IMAGES}</p>
          <div
            className="dropzone"
            role="group"
            aria-label="이미지 끌어놓기 영역"
            onDragOver={(e) => e.preventDefault()}
            onDrop={onDrop}
          >
            <label htmlFor="image-input">이미지 선택 또는 여기에 끌어놓기</label>
            <input
              id="image-input"
              type="file"
              aria-label="이미지 첨부"
              accept="image/*"
              multiple
              onChange={onFiles}
            />
          </div>
          {images.map((a, i) => (
            <div className="attach-row" key={`${a.file.name}-${i}`}>
              <ImagePreview file={a.file} />
              <div className="attach-body">
                <span className="attach-name">{a.file.name}</span>
                <input
                  aria-label={`이미지 설명 ${i}`}
                  value={a.description}
                  onChange={(e) => setDescription(i, e.target.value)}
                  placeholder="설명 (선택: 입력하면 비전 호출 생략)"
                />
              </div>
              <button type="button" className="btn-sm" onClick={() => removeImage(i)}>
                제거
              </button>
            </div>
          ))}
        </fieldset>

        {memberWithoutGrant && (
          <div className="callout">
            <Info size={16} aria-hidden="true" />
            <p>
              AI 서비스 토큰이 없어 저품질 초안으로 작성돼요.
              {liteRemaining !== null && ` 이번 달 남은 횟수: ${liteRemaining}회`}
            </p>
          </div>
        )}

        {/* Grant list still loading: wait, so the default Grant is in place before sending. */}
        <button type="submit" className="btn-primary btn-block" disabled={loading || grants.loading}>
          초안 생성
        </button>
      </form>

      <DraftResult
        loading={loading}
        stage={stage}
        elapsedSeconds={elapsedSeconds}
        markdown={markdown}
        generalStyle={generalStyle}
        tier={draftTier}
        provider={providerUsed}
        provenanceCount={provenanceCount}
        error={error}
        copied={copied}
        onCopy={copyDraft}
        onDownload={downloadDraft}
      />
    </section>
  );
}

function materialLabel(r: { requestedAt?: string; keyword?: string; runId: string }): string {
  const when = formatKstDateTime(r.requestedAt) || r.runId;
  return `${when} · ${r.keyword || "키워드 없음(이전 형식)"}`;
}

// Read-only preview of the collected material: overview plus section headings and points.
function MaterialPreview({ summary }: { summary: ResearchSummaryData }) {
  const sections = summary.sections ?? [];
  const legacy = [...(summary.facts ?? []), ...(summary.generatedInterpretation ?? [])];
  return (
    <div className="material-preview" aria-label="글 재료 미리보기">
      {summary.overview ? <p>{summary.overview}</p> : null}
      {sections.length > 0 || legacy.length > 0 ? (
        <details>
          <summary>항목 펼치기/접기</summary>
          {sections.map((s, i) => (
            <div key={i}>
              <strong>{s.heading}</strong>
              <ul>
                {(s.points ?? []).map((p, j) => (
                  <li key={j}>{p.text}</li>
                ))}
              </ul>
            </div>
          ))}
          {sections.length === 0 && (
            <ul>
              {legacy.map((p, j) => (
                <li key={j}>{p.text}</li>
              ))}
            </ul>
          )}
        </details>
      ) : null}
      {!summary.overview && sections.length === 0 && legacy.length === 0 ? <p>표시할 요약이 없어요.</p> : null}
    </div>
  );
}

function ImagePreview({ file }: { file: File }) {
  const [src, setSrc] = useState("");

  useEffect(() => {
    if (!URL.createObjectURL) return;
    const url = URL.createObjectURL(file);
    setSrc(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  return src ? <img src={src} alt={file.name} width={72} height={72} /> : <span aria-hidden="true" />;
}

// Prop-driven result renderer (mirrors ResultView's {loading, markdown?, error?} shape).
function DraftResult(props: {
  loading: boolean;
  stage: string;
  elapsedSeconds: number;
  markdown?: string;
  generalStyle?: boolean;
  tier?: DraftTier;
  provider?: DraftProvider;
  provenanceCount: number;
  error?: string;
  copied: boolean;
  onCopy: (text: string) => void;
  onDownload: (text: string) => void;
}) {
  const { loading, stage, elapsedSeconds, markdown, generalStyle, tier, provider, provenanceCount, error, copied, onCopy, onDownload } = props;
  if (loading) {
    return (
      <div className="callout page-section" role="status">
        <Info size={16} aria-hidden="true" />
        <div>
          <p>초안 생성 중...</p>
          <p className="meta">{stage}</p>
          <p className="meta mono">경과 시간: {elapsedSeconds}초</p>
        </div>
      </div>
    );
  }
  if (error) {
    return (
      <div className="callout callout-error page-section" role="alert">
        <CircleAlert size={16} aria-hidden="true" />
        <p>{error}</p>
      </div>
    );
  }
  if (markdown) {
    return (
      <div className="draft-result-inline">
        <div className="draft-result-actions">
          <div className="draft-result-heading">
            <h3 className="section-title">생성된 초안</h3>
            {provider && (
              <span className="badge badge-active"><Sparkles size={12} aria-hidden="true" />{provider === "gemini" ? "Gemini" : "Bedrock"}</span>
            )}
            {tier && (
              <span className={tier === "lite" ? "badge badge-pending" : "badge badge-active"}>
                {TIER_LABEL[tier]}
              </span>
            )}
          </div>
          <div>
            <button type="button" className="btn-sm btn-with-icon" onClick={() => onCopy(markdown)}>
              {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
              {copied ? "복사됨" : "복사"}
            </button>
            <button type="button" className="btn-sm btn-with-icon" onClick={() => onDownload(markdown)}>
              <Download size={14} aria-hidden="true" />
              다운로드
            </button>
          </div>
        </div>
        {provenanceCount > 0 && (
          <p className="meta" role="status">글 재료 출처 {provenanceCount}건을 사용했어요. 자세한 내용은 결과 탭에서 확인하세요.</p>
        )}
        {generalStyle && (
          <p className="callout" role="status">
            아직 학습한 글이 없어 일반 문체로 작성되었습니다. 스타일 학습을 마치면 내 문체가 반영됩니다.
          </p>
        )}
        <pre className="draft-output" aria-label="초안 결과">{markdown}</pre>
      </div>
    );
  }
  return null;
}