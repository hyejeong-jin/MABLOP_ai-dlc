// "사용자 매뉴얼": an index of topics on the left and the chosen topic on the right, so a reader
// jumps straight to what they need instead of scrolling through every step.
// Opened with the "?" button, and once after login unless the user chose "하루 동안 보지 않기".
import { useState } from "react";
import { ChevronLeft } from "lucide-react";

import { asset } from "../config";
import { Modal } from "./Modal";

export interface ManualTopic {
  id: string;
  group: string;
  title: string;
  image?: string;
  alt?: string;
  body: string;
  points: string[];
}

export const MANUAL_GROUPS = ["시작하기", "글쓰기", "더 알아보기"] as const;

export const MANUAL_STEPS: ManualTopic[] = [
  {
    id: "login",
    group: "시작하기",
    title: "가입하고 로그인하기",
    image: "manual/01-login.png",
    alt: "로그인 화면. 가입 신청 탭, 아이디와 비밀번호 입력칸, 로그인 버튼",
    body: "처음이라면 '가입 신청' 탭에서 신청하세요. 관리자가 승인하면 같은 화면에서 로그인하고 모든 기능을 바로 쓸 수 있어요. 따로 사용 권한을 신청할 필요는 없어요.",
    points: ["① 로그인과 가입 신청을 오가는 탭", "② 아이디와 비밀번호 (비밀번호는 10자 이상)", "③ 비밀번호를 잊었다면 '비밀번호를 잊으셨나요?'"],
  },
  {
    id: "header",
    group: "시작하기",
    title: "화면 위쪽 도구",
    image: "manual/07-header.png",
    alt: "화면 오른쪽 위의 종, 달, 물음표 버튼",
    body: "오른쪽 위 버튼으로 새 소식과 화면 모드, 이 안내를 열 수 있어요. 내 아이디는 왼쪽 아래에 있고, 누르면 마이페이지와 로그아웃이 나와요.",
    points: ["① 종: 업데이트 노트", "② 달·해: 다크 모드와 일반 모드", "③ 물음표: 사용자 매뉴얼 (지금 보는 안내)"],
  },
  {
    id: "learn",
    group: "글쓰기",
    title: "내 블로그 글 학습시키기 (말투 학습)",
    image: "manual/03-learn.png",
    alt: "스타일 학습 화면. 블로그 URL 입력, 포스트 수, 미리보기와 학습 시작 버튼",
    body: "네이버, 티스토리, 벨로그의 공개 글을 읽어 내 문체를 익혀요. 여기에 넣는 링크는 말투 학습용이에요. 학습이 끝난 글은 목록에서 눌러 내용을 보고 제목도 바꿀 수 있어요. 내 글은 회원별 비공개 저장 공간에 저장되고 다른 회원은 볼 수 없어요.",
    points: ["① AI에게 학습시킬 나의 블로그 URL", "② 공개 포스트 미리보기 후 학습 시작", "③ 학습 완료 목록의 글을 누르면 내용 확인과 제목 변경", "④ 보안 안내 카드: 내 글은 회원별 비공개 저장 공간에 저장돼요"],
  },
  {
    id: "research",
    group: "글쓰기",
    title: "글 재료 모으기 (정보 수집)",
    image: "manual/08-research.png",
    alt: "글 재료 수집 화면. 키워드 입력칸, 자료 수집하기 버튼, 개요와 소제목별 항목, 제목 아이디어, 키워드, 이 재료로 초안 쓰러 가기 버튼",
    body: "쓰고 싶은 주제의 키워드를 하나 넣으면 웹 검색 결과를 모아 개요, 소제목별 항목, 제목 아이디어, 키워드로 정리해 줘요. 수집 중에는 지금 어느 단계인지 진행 표시가 보여요. 참고 링크는 선택이고 최대 5개까지 넣을 수 있어요. 네이버 블로그 링크는 수집할 수 없어요.",
    points: ["① 키워드 입력", "② 자료 수집하기와 단계별 진행 표시", "③ 개요·소제목별 항목·제목 아이디어·키워드로 정리", "④ 이 재료로 초안 쓰러 가기: 초안 작성의 글 재료에 바로 연결돼요"],
  },
  {
    id: "draft",
    group: "글쓰기",
    title: "초안 쓰기",
    image: "manual/04-draft.png",
    alt: "초안 작성 화면. 제목, 개요, 메모 입력칸, 글 재료 선택과 미리보기, 초안 생성 버튼",
    body: "제목, 개요, 메모를 적고 초안 생성을 누르세요. 이미지는 최대 10장까지 첨부할 수 있어요. 글 재료는 여러 개를 골라 함께 쓸 수 있어요. 말투는 학습한 내 글에서, 정보는 글 재료에서 가져와요. 완성된 초안은 타이핑하듯 차례로 나타나요.",
    points: ["① 사용할 모델: Bedrock(기본), Gemini, 내 API key", "② 제목과 개요", "③ 메모: 방향성, 말투, AI에게 요청할 내용", "④ 글 재료 (선택, 여러 개 가능)", "⑤ 초안 생성"],
  },
  {
    id: "develop",
    group: "글쓰기",
    title: "본문 디벨롭하기 (마블로브와 대화)",
    image: "manual/05-result.png",
    alt: "본문 디벨롭하기 화면. 왼쪽에 초안 목록, 오른쪽에 마블로브와의 대화와 현재 본문",
    body: "초안 하나가 대화방 하나예요. 왼쪽에서 초안을 고르고, 아래 입력칸에 고칠 점을 말하면 마블로브가 본문을 고쳐 줘요. 대화할수록 본문이 조금씩 나아지고, 최신 본문은 마블로브의 마지막 답변 안에 있어요.",
    points: ["① 왼쪽: 내 초안 목록 (새 초안 만들기)", "② 내 요청은 오른쪽, 마블로브의 답은 왼쪽", "③ 최신 본문의 복사·다운로드", "④ Enter로 보내기, Shift+Enter로 줄바꿈", "⑤ 내 API key를 연결했다면 입력칸에서 답변 모델을 고를 수 있어요"],
  },
  {
    id: "own-key",
    group: "글쓰기",
    title: "내 API key로 원하는 모델 쓰기 (예: Claude Opus)",
    body: "Claude, ChatGPT, Gemini의 API key를 마이페이지에 연결하면 초안 작성과 본문 디벨롭하기에서 내가 고른 모델로 글을 써요. 사용 요금은 내 API 계정에 청구돼요. Claude Pro나 ChatGPT Plus 같은 구독은 API key와 별개라서, 각 서비스의 개발자 콘솔(Claude는 console.anthropic.com)에서 key를 만들고 결제 수단을 등록해야 해요.",
    points: [
      "① 마이페이지 → '내 API key로 원하는 모델 쓰기'에서 서비스를 고르고 key를 붙여넣어 연결하기",
      "② 연결할 때 실제로 쓸 수 있는 key인지 확인하고, 쓸 수 있는 모델 목록을 불러와요",
      "③ 모델 목록에서 원하는 모델(예: Claude Opus)을 골라요",
      "④ 초안 작성의 '사용할 provider'에서 '내 API key'를 고르세요",
      "⑤ 본문 디벨롭하기 입력칸 옆에서 답변 모델을 내 모델로 바꿀 수 있어요",
      "⑥ key는 서버의 암호화 저장소에만 보관되고 화면에는 앞뒤 몇 글자만 보여요. 언제든 삭제할 수 있어요",
    ],
  },
  {
    id: "voicebox",
    group: "더 알아보기",
    title: "사용자의 목소리함",
    image: "manual/09-voicebox.png",
    alt: "사용자의 목소리함 화면. 문의 남기기 버튼과 분류, 제목, 내용 입력칸, 운영자 답변(Re:)이 달린 문의 목록",
    body: "운영자나 개발자에게 MABLOP 서비스에 대해 의견이나 문의를 남기는 곳이에요. 예를 들어 '6개월 전에 작성한 초안이 보이지 않아요.'라고 질문하거나, '링크를 6개 이상 넣고 싶어요!'라고 건의할 수 있어요. 남긴 글은 운영자와 나만 볼 수 있어요.",
    points: ["① 문의 남기기 버튼을 누르면 작성 폼이 열려요", "② 분류·제목·내용을 적어 등록", "③ 내 문의 목록과 운영자 답변(Re:)", "④ 상태: 새 의견, 검토 중, 확인됨, 보관됨"],
  },
  {
    id: "usage",
    group: "더 알아보기",
    title: "사용량과 활동 보기",
    image: "manual/06-usage.png",
    alt: "마이페이지의 내 월 사용량과 포스트 작성 활동",
    body: "마이페이지에서 이번 달 비용, 모델별 사용량, 누적 토큰을 볼 수 있어요. 내 API key로 쓴 사용량은 여기 포함되지 않고 내 API 계정에서 확인해요. 포스트 작성 활동은 최근 1년을 달력으로 보여 줘요.",
    points: ["① 이번 달 예상 비용과 누적 토큰", "② 모델별 비용 표", "③ 포스트 작성 활동: 최근 1년 달력, 진할수록 활동이 많은 날", "④ 날짜 칸 위에 올리면 날짜, 초안·학습 횟수"],
  },
];

interface Props {
  onClose: () => void;
  /** First-view mode after login: shows the "하루 동안 보지 않기" checkbox. */
  welcome?: boolean;
  onHideToday?: () => void;
}

export function ManualDialog({ onClose, welcome = false, onHideToday }: Props) {
  const [hideToday, setHideToday] = useState(false);
  const [currentId, setCurrentId] = useState(MANUAL_STEPS[0].id);
  // Narrow screens show either the index or one topic; "목록" returns to the index.
  const [mobileTopicOpen, setMobileTopicOpen] = useState(false);
  const current = MANUAL_STEPS.find((s) => s.id === currentId) ?? MANUAL_STEPS[0];

  function close() {
    if (welcome && hideToday) onHideToday?.();
    onClose();
  }

  function open(id: string) {
    setCurrentId(id);
    setMobileTopicOpen(true);
  }

  const footer = (
    <>
      {welcome ? (
        <label className="check-line">
          <input type="checkbox" checked={hideToday} onChange={(e) => setHideToday(e.target.checked)} />
          하루 동안 보지 않기
        </label>
      ) : (
        <span />
      )}
      <button type="button" className="btn-primary" onClick={close}>
        {welcome ? "확인했어요" : "닫기"}
      </button>
    </>
  );

  return (
    <Modal title="사용자 매뉴얼" onClose={close} footer={footer} wide>
      {welcome && <p className="meta manual-lead">처음 오셨나요? 궁금한 항목을 골라 보세요. 가입 → 말투 학습 → 초안 쓰기 순서면 첫 초안까지 만들 수 있어요.</p>}
      <div className={mobileTopicOpen ? "manual-layout is-topic" : "manual-layout"}>
        <nav className="manual-index" aria-label="매뉴얼 목차">
          {MANUAL_GROUPS.map((group) => (
            <div key={group} className="manual-group">
              <p className="manual-group-title">{group}</p>
              <ul>
                {MANUAL_STEPS.filter((s) => s.group === group).map((s) => (
                  <li key={s.id}>
                    <button
                      type="button"
                      className="manual-index-item"
                      aria-current={s.id === current.id ? "true" : undefined}
                      onClick={() => open(s.id)}
                    >
                      {s.title}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>

        <article className="manual-topic" aria-labelledby="manual-topic-title">
          <button type="button" className="btn-sm btn-with-icon manual-back" onClick={() => setMobileTopicOpen(false)}>
            <ChevronLeft size={14} aria-hidden="true" />
            목록
          </button>
          <h3 id="manual-topic-title">{current.title}</h3>
          <p>{current.body}</p>
          {current.image && (
            <figure className="manual-figure">
              <img src={asset(current.image)} alt={current.alt ?? current.title} />
            </figure>
          )}
          <ul className="manual-points">
            {current.points.map((point) => (
              <li key={point}>{point}</li>
            ))}
          </ul>
        </article>
      </div>
      <p className="meta">문의는 개발자 hyejeong.jin에게 해 주세요.</p>
    </Modal>
  );
}