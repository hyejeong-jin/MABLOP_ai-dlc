# Requirements Document

## Introduction

MABLOP의 글 재료 수집과 초안 작성 흐름을 사용자가 진행 상황과 근거를 신뢰할 수 있는 형태로 개선하고, 생성된 초안을 저비용 대화형 AI와 여러 턴에 걸쳐 발전시키는 기능이다. 현재 화면의 단순한 `수집중...` 버튼, 초안의 일괄 출력, 붙여넣기 재료 입력, 재료가 없는데도 표시되는 출처 6건, 결과 탭의 Markdown·글 재료 중복 표시를 해결한다.

현재 코드의 `Research_Run`, `Info_Source`, provenance, `generate-draft`, 관리자 Gemini key 저장소와 비용 원장을 확장하되, VOC 게시판, 기존 연구 출처 수집, 사용자 prefix 격리, style/research 분리와 관리자 모드의 일반 사용자 탭 숨김 정책을 보존한다.

## Glossary

- **Member_Account**: 관리자 계정의 승인과 별도로, 가입 후 관리자가 계정을 승인하면 서비스에 로그인할 수 있는 일반 사용자 계정.
- **Admin_Account**: 계정 승인, provider 정책, Gemini key, VOC 운영과 비용 원장을 관리하는 관리자 계정.
- **Session_Token**: 인증된 사용자 ID와 역할을 서버가 검증하는 세션 자격 증명.
- **Research_Run**: 한 키워드와 선택적 링크를 바탕으로 글 재료를 수집하고 상태·요약·출처·사용량을 묶어 저장한 연구 실행 기록.
- **Info_Source**: Research_Run에 속한 개별 연구 출처. 성공·실패·건너뜀 상태와 provenance 정보를 가진다.
- **Draft**: 제목·개요·메모·이미지와 선택한 글 재료를 바탕으로 생성된 Markdown 초안.
- **Draft_Session**: 생성된 Draft 하나를 시작 문서로 삼아 사용자와 챗봇이 여러 턴의 수정 내용을 저장하는 대화 세션.
- **Material_Selection**: 초안 생성 요청에 포함할 Research_Run ID들의 순서가 보존된 중복 제거 목록.
- **Provenance**: Draft 또는 Draft_Session 응답에 실제 사용된 Research_Run·Info_Source·사용자 입력·provider·모델·비용 상태를 연결한 근거 정보.
- **Streaming_Response**: 생성 중인 Markdown 또는 챗봇 응답의 텍스트 조각을 순서대로 전달하는 응답.
- **Streaming_Fallback**: backend가 Streaming_Response를 제공하지 못하거나 중단될 때 완료 응답 또는 단계별 대체 상태로 전환하는 동작.
- **AI_Provider**: 초안·본문 발전에 사용할 Gemini 무료/저비용 API, DeepSeek 계열 API 또는 기존 Bedrock provider.
- **Provider_Policy**: 허용 provider, 모델, 사용자별 quota, 비용 상한, fallback, 개인정보 처리 규칙을 정의한 운영 정책.
- **Cost_Ledger**: provider·모델별 호출 수, 토큰, cache, 실패, 가격 상태와 추정 비용을 저장하는 비용 원장.
- **Account_Approval**: 관리자가 회원 가입을 승인하여 Member_Account가 서비스를 사용할 수 있게 하는 기존 계정 승인.
- **Bedrock_Grant_Gate**: 기존 Bedrock AI 토큰 신청·승인·GrantSelect·Grant 검증으로 서비스 접근을 제한하던 경로.
- **User_Prefix**: 사용자 ID를 포함해 research, source, draft, style, chat, usage 데이터를 분리하는 저장 경로 접두사.
- **VOC_Board**: 사용자의 의견·문의와 관리자 답변을 저장하는 기존 게시판.
- **Role_Markdown**: 챗봇의 역할·범위·금지사항·응답 원칙을 별도 Markdown 파일로 관리하는 정의 문서.

## Requirements

### 요구사항 1: 연구 수집 진행 상태 표시

**사용자 스토리:** 일반 사용자로서 글 재료 수집의 현재 진행 단계와 결과 상태를 확인하고 싶다. 그래서 수집이 멈췄는지 실패했는지 추측하지 않고 기다리거나 다시 시도할 수 있다.

#### 인수 기준

1. WHEN Member_Account가 자료 수집을 시작하면, THE Research_UI SHALL `준비`, `검색`, `출처 수집`, `요약`, `저장`의 단계별 진행 막대 또는 선 그래프를 표시한다.
2. WHILE Research_Run이 진행 중이면, THE Research_UI SHALL 현재 단계, 단계별 완료 여부와 진행 중 표시를 함께 표시한다.
3. WHEN Research_Run이 부분 성공·예산 소진·실패로 종료되면, THE Research_UI SHALL 종료 상태와 사용자에게 표시할 오류 또는 제한 사유를 연구 결과와 함께 표시한다.
4. WHEN Research_Run이 성공 또는 부분 성공으로 저장되면, THE Research_UI SHALL 완료 상태와 수집된 출처 수 및 사용량 요약을 표시한다.
5. IF backend가 단계별 진행 이벤트를 제공하지 않으면, THEN THE Research_UI SHALL 서버 응답의 시작·완료·실패 경계와 알려진 단계명을 사용해 오해를 유발하지 않는 결정적 진행 표시를 제공한다.
6. IF 수집이 실패하거나 연결이 끊기면, THEN THE Research_UI SHALL 마지막 확인 단계와 재시도 가능한 오류를 표시하고 저장된 성공 출처를 삭제하지 않는다.

### 요구사항 2: Research_Run 수집과 사용자 격리

**사용자 스토리:** 일반 사용자로서 수집한 연구 기록을 다시 열고 내 계정의 기록만 사용하고 싶다. 그래서 다른 사용자의 연구 자료가 섞이지 않는다.

#### 인수 기준

1. WHEN Member_Account가 키워드와 선택 링크로 수집을 요청하면, THE Research_Service SHALL 기존 Research_Run 계약에 따라 상태, 요약, Info_Source, provider 결과와 비용 제어 정보를 저장한다.
2. WHEN Member_Account가 최근 실행 목록이나 특정 Research_Run을 조회하면, THE Research_Service SHALL Session_Token의 user ID에 속한 기록만 반환한다.
3. IF 요청에 다른 사용자의 Research_Run ID 또는 Info_Source ID가 포함되면, THEN THE Research_Service SHALL 해당 자료를 반환하거나 초안 재료로 사용하지 않고 표준 not-found 또는 forbidden 결과를 반환한다.
4. WHEN Info_Source가 성공·실패·건너뜀 상태로 저장되면, THE Research_Service SHALL source ID, source type, 제목 또는 provider reference, URL 가능 여부, 상태, 오류 코드, 재시도 가능 여부와 수집 시각을 보존한다.
5. WHEN 연구 provider가 fallback, cache hit, quota 초과 또는 부분 실패를 일으키면, THE Research_Service SHALL 실행 순서, provider·model/endpoint, cache 상태, 제한 사유와 비용 상태를 provenance에 기록한다.

### 요구사항 3: 다중 연구 재료 선택과 generate-draft 전달

**사용자 스토리:** 초안 작성자로서 여러 Research_Run을 글 재료로 함께 선택하거나 제거하고 싶다. 그래서 여러 번 조사한 내용을 한 초안에 반영할 수 있다.

#### 인수 기준

1. WHEN 초안 작성 화면에서 글 재료 선택 영역을 열면, THE Draft_UI SHALL 현재 사용자가 소유한 Research_Run 목록을 표시하고 각 항목에 추가(+)와 제거(−) 동작을 제공한다.
2. WHEN Member_Account가 여러 Research_Run을 선택하면, THE Draft_UI SHALL 선택 순서와 각 연구의 키워드·상태를 표시하고 중복 Research_Run을 한 번만 선택한다.
3. WHEN Member_Account가 선택한 재료로 초안을 생성하면, THE Draft_UI SHALL `generate-draft` 요청에 `researchRunIds` 목록을 전달한다.
4. WHEN backend가 `researchRunIds`를 받으면, THE Draft_Service SHALL 각 Research_Run의 소유권을 검증하고 성공한 Info_Source와 요약을 정보 영역으로 결합해 초안 provider에 전달한다.
5. IF 선택된 Research_Run 중 하나가 실패·부분 성공·조회 불가 상태이면, THEN THE Draft_Service SHALL 사용 가능한 선택 자료를 보존하고 제외된 자료와 사유를 응답 상태에 표시한다.
6. THE Draft_UI SHALL 기존 `materialText` 또는 붙여넣을 재료 입력을 표시하거나 `generate-draft` 요청에 전송하지 않는다.
7. WHEN Material_Selection이 비어 있으면, THE Draft_Service SHALL 정보 재료 없는 초안을 생성하고 해당 요청에 Research_Run 또는 Info_Source provenance를 생성하지 않는다.
8. WHEN 여러 Research_Run의 동일 Info_Source가 결합되면, THE Draft_Service SHALL source ID 기준으로 한 번만 전달하고 provenance에도 한 번만 표시한다.

### 요구사항 4: 초안 생성의 점진 표시와 fallback

**사용자 스토리:** 초안 작성자로서 생성 중인 본문이 GPT처럼 점진적으로 표시되길 원한다. 그래서 생성이 끝날 때까지 빈 화면에서 기다리지 않는다.

#### 인수 기준

1. WHEN 초안 생성 요청이 접수되면, THE Draft_UI SHALL 준비·이미지 처리·재료 로딩·본문 생성·저장 단계와 현재 상태를 표시한다.
2. WHEN backend와 선택된 AI_Provider가 Streaming_Response를 지원하면, THE Draft_Service SHALL 생성된 Markdown 조각을 순서대로 전달하고 THE Draft_UI SHALL 조각을 수신한 순서대로 타이핑 효과처럼 표시한다.
3. WHEN backend 또는 AI_Provider가 Streaming_Response를 지원하지 않으면, THE Draft_Service SHALL 동기 완료 응답을 사용하고 THE Draft_UI SHALL 수신된 전체 Markdown을 짧은 지연을 둔 점진 표시 또는 완료 상태로 표시한다.
4. IF Streaming_Response가 생성 중 중단되면, THEN THE Draft_Service SHALL 저장된 완성 초안 또는 재생성 가능한 실패 상태를 반환하고 THE Draft_UI SHALL 마지막 표시 본문과 중단 사유를 구분해 표시한다.
5. WHEN 초안이 저장되면, THE Draft_Service SHALL 스트리밍 화면의 누적 텍스트와 저장된 Markdown이 동일하도록 최종 본문을 확정한다.
6. IF 이미지 처리·provider 호출·저장 중 오류가 발생하면, THEN THE Draft_UI SHALL 단계명과 오류를 표시하고 사용자가 중복 요청 없이 재시도할 수 있게 한다.

### 요구사항 5: 재료 없는 provenance 정합성

**사용자 스토리:** 초안 작성자로서 실제 사용한 출처만 결과에서 확인하고 싶다. 그래서 재료를 선택하지 않은 초안에 가짜 출처가 나타나지 않는다.

#### 인수 기준

1. WHEN Material_Selection과 Info_Source 입력이 모두 없으면, THE Draft_Service SHALL provenance를 생성하지 않거나 빈 provenance로 반환하며 출처 수를 기록하지 않는다.
2. WHEN Draft가 Research_Run 재료를 실제로 사용하면, THE Draft_Service SHALL 사용된 Research_Run ID와 실제 사용된 성공 Info_Source ID만 provenance에 포함한다.
3. WHEN 결과 탭에서 출처를 표시하면, THE Result_UI SHALL provenance의 실제 source 목록과 연결된 fact segment만 표시하고 임의의 기본 출처 수를 표시하지 않는다.
4. IF provenance에 source가 없고 재료도 없으면, THEN THE Result_UI SHALL `사용한 글 재료` 영역, provenance 안내와 출처 수를 표시하지 않는다.
5. WHEN provenance에 source가 있으면, THE Result_UI SHALL 실제 사용 출처 수와 각 출처의 제목·도메인·안전한 URL을 표시하고 generated·unverified·user-input 내용을 출처 링크로 가장하지 않는다.
6. WHEN 결과를 새로 조회하거나 다른 Draft를 선택하면, THE Result_UI SHALL 이전 Draft의 provenance와 출처 수를 초기화한 뒤 현재 Draft 응답만 표시한다.

### 요구사항 6: 본문 디벨롭하기와 다중 턴 Draft_Session

**사용자 스토리:** 사용자로서 생성된 초안을 출발점으로 챗봇과 대화하며 본문을 여러 차례 수정하고 발전시키고 싶다. 그래서 매번 새 초안을 만들지 않고 하나의 글을 완성할 수 있다.

#### 인수 기준

1. WHEN 일반 사용자가 결과 화면에 진입하면, THE Result_UI SHALL 탭 이름을 `본문 디벨롭하기`로 표시한다.
2. WHEN 사용자가 생성된 Draft 하나를 선택하면, THE Draft_Session SHALL 해당 Draft를 초기 본문으로 연결하고 사용자 메시지와 챗봇 응답의 순서를 표시한다.
3. WHEN 사용자가 수정 요청을 보내면, THE Chat_Service SHALL 현재 Draft_Session, 사용자 ID, 현재 본문과 대화 이력을 검증한 뒤 다음 응답을 생성한다.
4. WHEN 챗봇 응답이 생성되면, THE Chat_UI SHALL 응답을 Streaming_Response 또는 Streaming_Fallback 규칙으로 점진 표시하고 완료된 턴을 저장한다.
5. WHEN 사용자가 여러 턴을 완료하면, THE Draft_Session SHALL 각 턴의 입력·출력·시각·provider·모델·비용 상태를 저장하고 최신 본문을 다시 열 수 있게 한다.
6. IF 사용자가 다른 사용자의 Draft 또는 Draft_Session ID를 요청하면, THEN THE Chat_Service SHALL 해당 본문·이력·재료를 반환하지 않는다.
7. WHEN Draft의 Markdown 본문과 사용한 글 재료의 표시 텍스트가 동일하면, THE Draft_UI SHALL 동일 내용을 두 번 표시하지 않고 본문과 provenance 중 한 위치에만 표시한다.
8. WHEN Draft와 사용한 글 재료의 내용이 다르면, THE Draft_UI SHALL Markdown 본문과 사용한 글 재료를 각각 구분된 영역으로 표시한다.
9. IF 챗봇 provider가 quota·네트워크·정책 오류를 반환하면, THEN THE Chat_UI SHALL 현재까지 저장된 본문과 대화 이력을 보존하고 재시도 또는 provider fallback 상태를 표시한다.

### 요구사항 7: Role_Markdown과 챗봇 안전 범위

**사용자 스토리:** 운영자로서 챗봇의 역할과 응답 원칙을 코드와 분리해 검토하고 수정하고 싶다. 그래서 본문 발전 기능의 행동 기준을 일관되게 관리한다.

#### 인수 기준

1. THE Chat_Service SHALL 챗봇 역할, 글쓰기 범위, 사용자 요청 우선순위, 사실·출처 처리 원칙, 개인정보 보호와 금지 행동을 별도 Role_Markdown 파일에서 로드한다.
2. WHEN Draft_Session이 시작되거나 재개되면, THE Chat_Service SHALL 해당 Role_Markdown의 버전 또는 식별자를 세션 메타데이터에 기록한다.
3. IF Role_Markdown을 읽을 수 없거나 형식이 유효하지 않으면, THEN THE Chat_Service SHALL 본문 변경을 실행하지 않고 운영자가 확인할 수 있는 설정 오류를 반환한다.
4. THE Role_Markdown SHALL 사용자 비밀값, 다른 사용자의 자료, 시스템 자격 증명과 무관한 본문 발전 지시만 허용한다.

### 요구사항 8: 비용 최우선 AI_Provider 정책

**사용자 스토리:** 운영자로서 품질을 유지하면서 비용이 가장 낮은 AI provider를 선택하고 싶다. 그래서 Gemini 무료/저비용 API와 DeepSeek 계열을 비교하고 필요할 때 기존 Bedrock과 안전하게 fallback한다.

#### 인수 기준

1. THE Provider_Policy SHALL Gemini 무료/저비용 API와 DeepSeek 계열의 모델·무료 한도·입출력 단가·지역·개인정보 조건·지원하는 스트리밍 여부를 비교 가능한 항목으로 관리한다.
2. WHEN provider 정책을 활성화하면, THE Provider_Policy SHALL 기본 provider, 모델, 사용자별 일·월 quota, 호출·토큰 비용 상한, fallback 순서와 중단 조건을 명시한다.
3. WHEN 일반 사용자가 초안 또는 본문 디벨롭 provider를 선택하지 않으면, THE Draft_Service SHALL Provider_Policy의 비용 최우선 기본 provider를 사용한다.
4. WHEN 선택된 provider가 무료 한도·quota·비용 상한을 초과하면, THE Draft_Service SHALL 추가 호출을 차단하고 정책에서 허용한 다음 provider로만 fallback한다.
5. IF fallback이 허용되지 않거나 모든 provider가 quota를 초과하면, THEN THE Draft_Service SHALL 사용자에게 생성 실패와 재시도 가능 여부를 표시하고 무제한 재호출하지 않는다.
6. WHEN provider 호출이 수행되면, THE Cost_Ledger SHALL provider·모델·기능·호출 수·입출력 토큰·cache hit·실패·가격 등록 상태·추정 비용을 기록한다.
7. IF provider의 가격 정보가 등록되지 않으면, THEN THE Cost_Ledger SHALL `unregistered` 상태와 비용 미산정 사유를 기록하고 이를 0원 또는 0달러 사용량으로 합산하지 않는다.
8. THE Provider_Policy SHALL API key를 브라우저·응답·로그·prompt·provenance에 노출하지 않고 서버 측 secret 경계에서만 사용한다.

### 요구사항 9: Gemini key 재사용과 개인정보·사용자 격리

**사용자 스토리:** 운영자로서 기존 관리자 Gemini key 기능을 재사용하면서도 사용자의 글과 비용을 서로 격리하고 싶다. 그래서 provider를 저비용으로 운영해도 비밀값과 개인 자료가 섞이지 않는다.

#### 인수 기준

1. WHEN Gemini가 선택되면, THE Draft_Service SHALL 기존 관리자 Gemini key status·register·rotate·disable 기능 또는 동일한 서버 저장소와 정책을 재사용한다.
2. WHEN Member_Account가 Gemini를 호출하면, THE Draft_Service SHALL 서버가 주입한 활성 key만 사용하고 요청 body의 key·role·userId를 권한 근거로 사용하지 않는다.
3. WHEN provider 요청을 만들면, THE Draft_Service SHALL 현재 Session_Token의 User_Prefix에 속한 Draft, Research_Run, Style_Profile과 해당 사용자의 대화 이력만 결합한다.
4. IF 개인정보 또는 사용자가 입력한 민감 정보가 provider 전송 정책에 위배되면, THEN THE Draft_Service SHALL 전송을 차단하거나 정책에 정의된 비식별화 안내를 반환한다.
5. WHEN 비용 원장과 provenance를 저장하면, THE Draft_Service SHALL API key, access token, 원문 secret, 전체 prompt와 다른 사용자의 식별 정보를 저장하지 않는다.
6. WHEN 관리자 전체 비용을 조회하면, THE Admin_Service SHALL 사용자별 집계를 제공하되 일반 사용자의 원문 본문·prompt·key를 노출하지 않는다.

### 요구사항 10: 가입 승인 기반 서비스 접근과 Bedrock_Grant_Gate 제거

**사용자 스토리:** 가입 승인을 받은 회원으로서 별도의 AI 토큰 신청 없이 서비스를 사용하고 싶다. 그래서 관리자의 Bedrock 권한 승인 절차를 기다리지 않는다.

#### 인수 기준

1. WHEN Account_Approval이 완료되면, THE Auth_Service SHALL Member_Account가 연구 수집·스타일 학습·초안 생성·본문 디벨롭·VOC 기능을 사용할 수 있게 한다.
2. THE Auth_Service SHALL 연구·스타일·초안·본문 디벨롭 진입 조건에서 Bedrock_Grant_Gate, AI 토큰 신청, Grant 승인, GrantSelect와 Grant gate 검증을 제거한다.
3. THE Member_UI SHALL 마이페이지와 초안·연구 화면에서 AI 서비스 토큰 신청·승인·GrantSelect 관련 UI와 action을 표시하거나 호출하지 않는다.
4. THE Admin_UI SHALL 관리자 권한 관리 화면에서 AI 토큰 신청·승인·GrantSelect·Grant revoke 관련 UI와 action을 제거한다.
5. WHEN Member_Account가 서비스를 호출하면, THE Access_Controller SHALL Session_Token의 승인된 계정 상태와 역할만 검사하고 body의 grantId·role·userId를 접근 근거로 사용하지 않는다.
6. WHEN Admin_Account가 관리자 기능을 사용하면, THE Access_Controller SHALL 기존 관리자 권한 검증을 유지하고 일반 사용자 데이터에 대한 무단 접근을 차단한다.
7. WHEN Account_Approval이 완료되지 않았거나 계정이 비활성화되면, THE Auth_Service SHALL 서비스 접근을 거부하고 기존 계정 상태 오류를 반환한다.

### 요구사항 11: 관리자 모드와 기존 기능 보존

**사용자 스토리:** 관리자로서 일반 사용자 작업 화면은 숨긴 채 계정·provider·VOC·비용 운영 화면만 보고 싶다. 동시에 기존 서비스 데이터를 잃지 않고 운영할 수 있어야 한다.

#### 인수 기준

1. WHEN Admin_Account가 로그인하면, THE Admin_UI SHALL 스타일 학습·글 재료 수집·초안 작성·본문 디벨롭하기·사용자의 목소리함의 일반 사용자 탭을 숨기고 관리자 계정 관리·Gemini key·VOC 운영 게시판·전체 비용 탭만 표시한다.
2. IF Admin_Account가 숨겨진 일반 사용자 화면의 URL·state·action을 직접 요청하면, THEN THE Access_Controller SHALL 서버에서 forbidden 결과를 반환한다.
3. WHEN Member_Account가 로그인하면, THE Member_UI SHALL 관리자 계정 관리·Gemini key·전체 비용 탭과 관리자 전용 action을 표시하지 않는다.
4. THE System SHALL 기존 VOC_Board의 사용자 작성, 목록, 상태, 관리자 답변과 소유자 검증을 유지한다.
5. THE System SHALL 기존 링크 기반 연구, 안전한 URL/SSRF 검증, provider 부분 실패·cache·예산 제어와 Research_Run 조회를 유지한다.
6. THE System SHALL User_Prefix를 사용해 사용자별 research, source, draft, style, chat, usage 데이터를 격리한다.
7. THE System SHALL style 학습 데이터와 research 글 재료를 서로 다른 저장·prompt 영역으로 유지하고 research 글 재료를 style 학습에 사용하지 않는다.
8. THE System SHALL 기존 Cost_Ledger의 과거 기록, provider별 집계, 가격 미등록 상태와 관리자 전체 비용 조회 계약을 보존한다.
9. WHEN 기존 Draft를 조회·복사·다운로드·삭제하면, THE System SHALL 기존 Draft history와 사용자 소유권 검증을 유지한다.

### 요구사항 12: 회귀 방지와 운영 관찰성

**사용자 스토리:** 운영자와 개발자로서 새 기능이 기존 계약을 깨뜨리지 않았는지 검증하고 싶다. 그래서 배포 전 핵심 동작과 실패 경로를 확인할 수 있다.

#### 인수 기준

1. WHEN 새 기능의 테스트를 실행하면, THE Test_Suite SHALL 재료 없음, 단일 Research_Run, 다중 Research_Run, 중복 source, partial/failed run, streaming 지원·미지원·중단, provider quota와 fallback을 각각 검증한다.
2. WHEN 사용자 격리 테스트를 실행하면, THE Test_Suite SHALL 사용자 A가 사용자 B의 Research_Run·Info_Source·Draft·Draft_Session·style·usage를 읽거나 사용할 수 없음을 검증한다.
3. WHEN provenance 테스트를 실행하면, THE Test_Suite SHALL 재료 없음 요청에서 provenance·안내·출처 수가 숨겨지고 재료 사용 요청에서 실제 source만 표시됨을 검증한다.
4. WHEN UI 회귀 테스트를 실행하면, THE Test_Suite SHALL 수집 진행 단계·오류·완료 상태, 초안 점진 표시, `본문 디벨롭하기` 탭, 붙여넣기 입력 제거와 관리자 탭 숨김을 검증한다.
5. WHEN 비용·권한 회귀 테스트를 실행하면, THE Test_Suite SHALL Account_Approval만으로 허용되는 서비스 접근, Bedrock_Grant_Gate 제거, 관리자 key 보호, quota·fallback·Cost_Ledger 기록을 검증한다.
6. IF 새 기능이 기존 VOC_Board, 링크 Research_Run, User_Prefix, style/research 분리, Draft history 또는 Cost_Ledger의 보존 기준을 변경하면, THEN THE System SHALL 해당 변경을 명시적인 호환성 오류로 보고하고 배포를 진행하지 않는다.

## Correctness Properties

다음 속성은 구현 방식과 무관하게 자동화 테스트와 통합 테스트에서 유지되어야 한다.

- **Property 1 — 진행 상태 단조성:** 한 Research_Run의 표시 단계는 이전 단계로 되돌아가지 않으며, 성공·부분 성공·예산 소진·실패 중 정확히 하나의 종결 상태로 끝난다.
- **Property 2 — 연구 재료 선택 보존:** 임의의 중복 Research_Run 선택 목록에 대해 전송 목록은 소유권이 검증된 ID만 포함하고, 순서를 보존하며, 각 ID를 최대 한 번 포함한다.
- **Property 3 — 연구 재료 전달:** `generate-draft(researchRunIds)`에 포함된 각 유효 Research_Run의 허용된 정보가 prompt 정보 영역과 provenance에 연결되고, 선택하지 않은 Research_Run의 정보는 포함되지 않는다.
- **Property 4 — 스트리밍 등가성:** 같은 입력에 대해 Streaming_Response 조각을 순서대로 이어 붙인 결과와 Streaming_Fallback의 최종 Markdown은 저장된 Draft Markdown과 동등하다.
- **Property 5 — provenance 정합성:** 재료가 없는 Draft의 실제 source 집합은 공집합이며, 재료가 있는 Draft의 provenance source 집합은 실제 사용된 성공 Info_Source 집합의 부분집합이다.
- **Property 6 — source 중복 제거:** 여러 Research_Run에 같은 Info_Source가 나타나도 결합 prompt와 provenance의 source ID는 한 번만 나타난다.
- **Property 7 — 대화 세션 순서:** Draft_Session의 턴을 어떤 저장·재조회 순서로 처리해도 사용자 메시지와 챗봇 응답의 순서 번호는 증가하고 최신 본문은 마지막 완료 응답과 일치한다.
- **Property 8 — Markdown 중복 억제:** Markdown 본문과 사용한 재료의 정규화된 표시 텍스트가 같으면 렌더링된 텍스트의 중복 occurrence 수는 1이고, 다르면 본문 영역과 재료 영역이 각각 존재한다.
- **Property 9 — provider 비용 상한:** 임의의 provider 실패·quota 조합에서 호출 수와 토큰 사용량은 Provider_Policy 상한을 넘지 않으며, fallback은 허용된 순서에서 최대 한 번씩만 실행된다.
- **Property 10 — 비밀값 비노출:** 모든 API 응답, 로그, provenance, Cost_Ledger 레코드와 사용자별 저장 데이터에는 provider API key·token·secret·원문 prompt가 포함되지 않는다.
- **Property 11 — 사용자 격리:** 서로 다른 Session_Token 사용자 A와 B에 대해 A의 User_Prefix에서 읽은 research·source·draft·chat·style·usage 데이터가 B의 응답에 나타나지 않는다.
- **Property 12 — 접근 권한 단순성:** Account_Approval이 완료된 활성 Member_Account는 grantId 없이 허용된 서비스를 사용할 수 있고, 미승인·비활성 계정은 거부되며, 요청 body의 role·userId·grantId 변조는 권한을 바꾸지 못한다.

## Regression Preservation

새 기능은 다음 기존 동작을 보존해야 한다.

- VOC_Board의 사용자 작성, 목록 조회, 상태 변경, 관리자 답변과 사용자·관리자 소유권 경계를 보존한다.
- 기존 링크 기반 Research_Run의 링크 개수, 안전한 URL/SSRF 검증, 부분 실패, cache hit/miss, 예산 제어와 출처 저장을 보존한다.
- 기존 User_Prefix 기반의 research/source/draft/style/usage 격리를 보존하고, 새 chat 데이터도 같은 사용자 경계에 추가한다.
- style 학습과 research 글 재료의 저장·검색·prompt 영역 분리를 보존하며, research 자료를 style 학습에 유입시키지 않는다.
- 기존 Draft history의 생성, 목록, 결과 조회, 복사, 다운로드, 삭제와 사용자 소유권 검증을 보존한다.
- 기존 관리자 Gemini key의 등록·교체·비활성화·상태 확인과 key 비노출 원칙을 보존한다.
- 기존 Cost_Ledger의 과거 원장, provider/model별 집계, 가격 미등록 상태, 관리자 전체 비용 조회를 보존한다.
- 관리자 모드에서 일반 사용자 탭을 숨기는 정책과 일반 사용자의 관리자 탭·action 차단을 보존한다.
- 기존 계정 가입, 관리자 Account_Approval, 로그인, 비활성 계정 차단과 사용자별 데이터 격리를 보존한다. 제거 대상은 Bedrock_Grant_Gate와 AI 토큰 신청·승인·GrantSelect UI/action뿐이다.
