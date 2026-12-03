# AI 초안 개발 챗봇 설계

## Overview

이 설계는 기존 MABLOP의 링크 기반 `Research_Run`과 동기식 `generate-draft`를 확장해 다음 흐름을 제공한다.

1. 회원 승인 후 별도의 Bedrock Grant 없이 연구를 실행한다.
2. 연구 단계와 부분 실패를 UI에 표시한다.
3. 하나 이상의 `researchRunIds`를 순서가 보존된 중복 제거 목록으로 선택한다.
4. 선택한 성공 `Info_Source`와 요약만 초안의 정보 영역과 provenance에 전달한다.
5. 초안 생성은 streaming을 우선 시도하되 현재 Lambda 동기 실행 환경에서 동작하는 fallback을 제공한다.
6. 저장된 초안을 `Draft_Session`의 시작 문서로 삼아 여러 chat turn으로 발전시킨다.
7. 비용이 가장 낮은 허용 provider를 선택하고 관리자 Gemini key를 서버 secret 경계에서 재사용한다.
8. 관리자에는 계정, Gemini key, VOC 운영, 전체 비용만 노출하고 일반 사용자 기능 탭은 숨긴다.

현재 코드의 주요 기준선은 다음과 같다.

- `backend/handler.py`: 단일 Lambda action dispatch와 `generate-draft`, research, Gemini key, 관리자 비용 action.
- `backend/access_controller.py`: Session_Token, role, 현재 Bedrock Grant gate, 관리자/회원 action 분리.
- `backend/research_store.py`: `users/{userId}/metadata/research-runs/`, `info-sources/`, summary 저장과 소유권 확인.
- `backend/drafting_engine.py`: style profile 조회, research/VOC 정보 영역, Markdown 생성·저장, provenance sidecar.
- `backend/s3store.py`: 모든 사용자 데이터의 `users/{userId}/` prefix 및 optimistic concurrency.
- `backend/admin_usage.py`, `usage_meter.py`: 과거 usage와 provider/model 비용 ledger 집계.
- `frontend/src/api.ts`, `frontend/src/App.tsx`: action 계약과 역할별 탭/결과 화면.

이 문서는 코드·배포·push·IAM을 변경하지 않는다. 실제 provider key, 운영 Gemini 호출, S3 쓰기, 배포도 수행하지 않는다.

## Architecture

### 논리 구성

```mermaid
flowchart LR
  UI[Member/Admin UI] -->|Session Token| API[API Lambda handler]
  UI -->|stream 요청| SF[Streaming Function URL adapter]
  SF --> API
  API --> AC[Access Controller]
  AC --> AUTH[Auth service]
  API --> RS[Research service/store]
  API --> DS[Draft service]
  DS --> SEL[Material selector]
  SEL --> RS
  DS --> ROLE[Role Markdown loader]
  DS --> POLICY[Provider policy]
  POLICY --> GEM[Gemini adapter]
  POLICY --> DEEP[DeepSeek adapter]
  POLICY --> BR[Bedrock adapter]
  GEM --> SECRET[Server secret boundary]
  BR --> SECRET
  DS --> CHAT[Draft Session service]
  RS --> S3[S3 user prefix]
  DS --> S3
  CHAT --> S3
  API --> LEDGER[Cost ledger]
  API --> ADMIN[Admin cost aggregation]
```

### 책임 경계

- **HTTP/API Lambda**는 JSON 계약, 인증, action dispatch, 오류 매핑을 담당한다. 기존 `handler.py`의 동기 action은 유지한다.
- **Streaming adapter**는 긴 작업의 상태/조각 전송만 담당한다. provider SDK, S3 저장, 최종 본문 확정은 Draft service에 위임한다.
- **Research service**는 기존 crawler/provider/cache/budget/SSRF 검증을 보존하고 진행 이벤트를 추가한다.
- **Draft service**는 `researchRunIds`를 해석하고, source dedupe, prompt 구성, provider fallback, Draft 및 provenance 저장을 담당한다.
- **Chat service**는 Draft_Session과 turn을 사용자 prefix 안에서 저장·조회하고, Role_Markdown과 provider policy를 적용한다.
- **Provider adapter**는 provider별 요청/응답/streaming 차이를 표준 `ProviderResult`로 변환한다. key와 전체 prompt는 adapter 밖으로 반환하지 않는다.

### Research 진행 이벤트와 UI fallback

Research pipeline은 다음 상태만 허용한다.

`preparing → searching → collecting_sources → summarizing → saving → completed|partial|budget_exhausted|failed`

각 이벤트는 다음 비밀 없는 구조를 갖는다.

```json
{
  "event": "research.progress",
  "runId": "run-...",
  "stage": "collecting_sources",
  "stageIndex": 2,
  "stageCount": 5,
  "status": "running",
  "completedStages": ["preparing", "searching"],
  "sourceCount": 3,
  "usage": {"requests": 2, "searchCalls": 1},
  "control": null,
  "occurredAt": "2025-01-01T00:00:00.000Z"
}
```

`errorMessage`에는 사용자에게 보여줄 제한 사유만 넣고 provider 응답, key, prompt는 넣지 않는다. `saving`은 source/summary/run 저장이 끝난 뒤 종결 상태를 전송한다. 연결이 끊겨도 이미 저장한 성공 source는 삭제하지 않고, 재조회 시 `get-research-run`이 저장 상태를 기준으로 복구한다.

UI는 이벤트가 있으면 이벤트 순서대로 표시한다. 이벤트가 없으면 다음 결정적 경계를 사용한다.

- 요청 전: `준비` active
- HTTP 응답 수신 전: `검색` active
- 응답에 source가 있거나 summary 처리가 시작되면: `출처 수집` 또는 `요약`으로 전환
- 저장된 run을 받으면: `저장` 완료 후 성공/부분 성공 표시
- 오류/연결 종료: 마지막으로 확인한 단계만 완료로 표시하고 다음 단계는 미확인으로 표시

따라서 fallback은 실제로 완료되지 않은 단계를 완료처럼 표시하지 않는다. 마지막 상태와 `retryable`, `control`을 함께 표시한다. 재시도는 새로운 run을 만들거나 서버가 idempotency key로 동일 요청을 재사용하며, 기존 성공 source는 보존한다.

### Streaming 선택과 현실적 fallback

현재 `handler.py`는 일반 Lambda의 단일 동기 JSON 응답이고 `drafting_engine.generate_draft`도 provider 호출 후 전체 Markdown을 저장해 반환한다. API Gateway의 일반 Lambda proxy 응답은 임의의 토큰 단위 streaming을 보장하지 않으므로 기존 endpoint를 억지로 SSE로 바꾸지 않는다.

권장 단계는 다음과 같다.

1. **동기 기준선**: 기존 `generate-draft`와 `chat-turn`은 완성 JSON을 반환한다. Lambda timeout, provider timeout, S3 저장 오류를 표준 오류로 처리한다.
2. **별도 streaming Function URL**: `stream-draft`와 `stream-chat-turn`을 별도 Lambda entry point로 배치하고 Function URL을 `RESPONSE_STREAM` 모드로 설정한다. 이 endpoint는 Session_Token을 직접 검증하고 CORS allowlist를 적용한다. API Gateway 경유 endpoint는 buffered 응답이므로 streaming capability를 거짓으로 선언하지 않는다.
3. **provider capability 협상**: provider adapter가 `supports_stream`을 반환한다. backend와 provider가 모두 지원할 때만 `draft.delta`/`chat.delta`를 전송한다.
4. **fallback**: Function URL을 사용할 수 없거나, provider가 streaming을 지원하지 않거나, 중간 stream이 끊기면 동일한 request id의 동기 완료 결과를 조회한다. 완료 Draft가 있으면 `completed`와 최종 Markdown을 반환하고, 없으면 `interrupted`와 재시도 가능 여부를 반환한다.

스트리밍 화면의 누적 텍스트는 서버가 저장한 최종 Markdown을 기준으로 확정한다. 클라이언트의 타이핑 효과는 표현 계층일 뿐 저장 기준이 아니다. 중복 요청은 `Idempotency-Key`와 `draftRequestId`로 막으며, retry는 기존 완료 결과를 재전달한다.

### 연구 재료 선택, dedupe, materialText 제거

`researchRunIds`는 배열이며 다음 계약을 갖는다.

- 최대 20개, 문자열 ID만 허용한다.
- 첫 등장 순서를 보존한다.
- 동일 run ID는 한 번만 남긴다.
- 서버는 각 ID를 현재 Session_Token의 사용자 prefix에서만 조회한다.
- 실패/조회 불가 run은 전체 요청을 실패시키지 않고 `excludedResearchRuns`에 `runId`, `reason`, `retryable`을 기록한다.
- 성공 run의 summary와 성공 source만 prompt 정보 영역에 전달한다.
- 여러 run에 같은 `sourceId`가 있으면 첫 등장 source만 전달한다.
- `materialText`, `researchRunId` 단수 입력, 붙여넣기 재료 UI는 새 계약에서 제거한다. backward compatibility 기간에는 `materialText`가 있으면 `bad_request`를 반환하거나 feature flag가 켜진 구버전 endpoint에서만 별도 처리하며, 새 endpoint에는 저장하지 않는다.

### Provenance와 결과 탭 중복 억제

provenance의 source 목록은 prompt에 실제로 넣은 성공 `Info_Source`의 subset이어야 한다. summary의 fact가 source ID를 참조하지 않거나 현재 source 목록에 없으면 `unverified`로 낮추며 source link를 만들지 않는다. `generated`, `unverified`, `user-input`은 출처 링크로 위장하지 않는다.

결과 UI는 새 Draft를 조회할 때 이전 provenance, source count, material panel state를 먼저 초기화한다. 정규화한 Markdown 표시 텍스트와 사용한 재료의 표시 텍스트가 같으면 재료 영역을 숨기고 provenance만 유지한다. 다르면 Markdown 본문과 `사용한 글 재료`를 분리한다. 재료가 없으면 provenance/source count 영역 자체를 렌더링하지 않는다.

## Components and Interfaces

### Backend components

#### Research progress

- `research.run_research(body, progress_sink=None)`
- `progress_sink(event)`는 저장·provider 호출을 막지 않는 best-effort callback이다.
- 기존 `research_store.save_research_bundle`을 사용하고, run에는 `stage`, `terminalStatus`, `controls`, `usage`를 additive field로 저장한다.
- 기존 `CostBudgetEvaluator`, safe URL/SSRF, cache hit/miss, partial provider 결과를 유지한다.

#### Material selector / Draft service

```python
normalize_research_run_ids(value) -> list[str]
resolve_materials(research_run_ids, owner_id) -> {
  "runs": [...],
  "sources": [...],
  "excludedResearchRuns": [...],
  "summary": {...},
}
```

`resolve_materials`는 소유권 검증, 첫 등장 순서, source ID dedupe, failed/skipped 제외, 최대 문자 수 제한을 한 곳에서 처리한다. `prompt_builder.build_prompt`에는 `research_context`를 정보 영역으로만 전달한다. style profile/vector index/raw-posts에는 research 자료를 쓰지 않는다.

새 요청:

```json
{
  "action": "generate-draft",
  "draftRequestId": "req-uuid",
  "researchRunIds": ["run-a", "run-b"],
  "title": "...",
  "outline": "...",
  "notes": "...",
  "imageKeys": [],
  "stream": true
}
```

응답:

```json
{
  "draftId": "draft-uuid",
  "status": "ready",
  "markdown": "# ...",
  "researchRunIds": ["run-a"],
  "excludedResearchRuns": [{"runId":"run-b","reason":"partial","retryable":true}],
  "provenance": {"sources": [], "segments": []},
  "provider": {"name":"gemini","model":"...","fallbackUsed":false},
  "usage": {"inputTokens": 0, "outputTokens": 0, "costStatus":"registered"}
}
```

재료가 없으면 `researchRunIds`, `provenance.sources`, source count를 빈 값으로 만들고 provenance sidecar를 생성하지 않거나 `sources: []`의 명시적 빈 응답만 반환한다. 기본 출처 6건 같은 임의 값은 금지한다.

#### Draft_Session / Chat service

권장 action 계약은 다음과 같다.

- `create-draft-session`: `{draftId, title?}` → session metadata와 초기 assistant turn 반환
- `get-draft-session`: `{sessionId}` → session, turns, 최신 본문, provenance 반환
- `list-draft-sessions`: `{limit?, cursor?}` → 현재 사용자 session만 반환
- `send-chat-turn`: `{sessionId, message, clientTurnId, stream?}` → delta stream 또는 완료 turn
- `resume-chat-turn`: `{sessionId, clientTurnId}` → 저장된 완료 결과 재전달
- `delete-draft-session`: `{sessionId}` → 소유권 확인 후 삭제/archived 처리

`send-chat-turn`은 서버에서 session owner, 현재 본문, turn sequence, Role_Markdown version, provider policy를 확인한 뒤 호출한다. 요청 body의 `userId`, `role`, `grantId`는 권한 근거로 사용하지 않는다. 완료된 turn만 저장하고, provider 실패 시 사용자 메시지와 이전 최신 본문은 보존한다.

#### Role_Markdown loader

파일 위치는 배포 패키지 내 `backend/prompts/role_markdown/v1.md`를 기본으로 한다. 운영 환경에서 바꿔야 할 경우에는 코드 밖 임의 경로가 아니라 `MABLOP_ROLE_MARKDOWN_KEY`가 가리키는 별도 읽기 전용 S3 설정 object를 사용하며, 허용 prefix와 버전을 allowlist로 검증한다. 기본 경로와 설정 key 모두 사용자 입력으로 직접 결정하지 않는다.

loader는 UTF-8 Markdown을 읽고 front matter 또는 첫 heading을 기준으로 `roleId`, `version`, `checksum`, `loadedAt`를 산출한다. 허용된 Role_Markdown은 역할, 글쓰기 범위, 사실/출처 표기, 개인정보 보호, 금지 행동만 포함하며 비밀값이나 시스템 credential을 포함하지 않는다. 읽기 실패, checksum 불일치, 필수 섹션 누락은 `configuration_error`로 처리하고 본문 변경을 실행하지 않는다. session metadata와 각 turn에는 role version/checksum만 저장한다.

#### Provider policy와 비용

`backend/gemini_key_store.py`, `gemini_policy.py`, `usage_meter.py`, `admin_usage.py`를 재사용한다. 비용 최우선 기본 순서는 관리자 설정으로 저장하되 예시는 다음과 같다.

1. 관리자 secret boundary의 Gemini key를 사용하는 무료/저비용 Gemini 모델
2. 정책상 허용된 DeepSeek 저비용 endpoint
3. 기존 Bedrock 모델

실제 순서는 가격표, 무료 quota, 지역, 개인정보 전송 조건, streaming 지원 여부를 포함한 `Provider_Policy`에 의해 결정된다. 가격이 등록되지 않은 provider는 `unregistered`로 원장에 남기고 비용 합계에 0으로 포함하지 않는다. 무료 한도/일·월 quota/추정 비용 상한을 넘으면 추가 호출을 차단하고 정책에 명시된 다음 provider로 최대 한 번 fallback한다. 무제한 재호출은 하지 않는다.

관리자 Gemini key API는 status/register/rotate/disable을 유지한다. key는 secret manager/SSM 또는 현재 `gemini_key_store`의 fake secret store 경계에서만 읽고, 브라우저·응답·로그·prompt·provenance·ledger에 저장하지 않는다. DeepSeek key도 동일한 경계를 사용한다. 테스트에서는 fake transport와 fake secret store만 사용한다.

#### Access controller / Grant Gate 제거

`backend/access_controller.py`의 `requires_grant`, `check_grant`, `grant_service` 호출과 `BEDROCK_ACTIONS` 기반 gate를 연구·스타일·초안·chat 경로에서 제거한다. `authorize`는 다음만 검사한다.

- 유효한 Session_Token
- account status가 `active`
- member/admin role
- action별 역할 허용
- rate/body cap

`grantId`, body `role`, body `userId`는 무시한다. `grant_service.py`와 기존 Grant action/저장 데이터는 migration 기간 동안 읽기 호환 또는 별도 deprecated action으로 남길 수 있지만 새 서비스 접근에는 사용하지 않는다. `frontend/src/grants`의 신청/선택 UI와 action 호출, 관련 localStorage를 제거한다. `frontend` account menu와 tests의 grant fixture/expectation을 승인 기반 fixture로 교체한다. `auth_messages.GRANT_REQUIRED`와 Grant 전용 테스트는 제거 대상 action에 대한 회귀가 없음을 확인한 뒤 deprecated compatibility만 남긴다.

#### 관리자 비용 API/UI

`admin-cost-summary`는 현재처럼 서버 account index를 순회하고 `admin_usage.admin_cost_summary`를 호출한다. 응답은 월별 전체 합계, provider/model별 rows, priced total, unpriced usage, 사용자별 aggregate만 포함한다. 원문 prompt, draft body, source excerpt, key는 포함하지 않는다. 일반 사용자는 action 자체가 403이다.

관리자 탭은 계정 관리, Gemini key, VOC 운영, 전체 비용만 표시한다. style/research/draft/chat/VOC 사용자 작성 탭은 숨긴다. URL 직접 호출도 서버에서 forbidden이다. 일반 사용자에게는 관리자 탭과 action을 노출하지 않는다. VOC board, 기존 링크 research, S3 prefix와 style/research 분리는 기존 store를 그대로 사용한다.

## Data Models

### Draft_Session

S3 key: `users/{userId}/chat/sessions/{sessionId}.json`

```json
{
  "v": 1,
  "sessionId": "session-uuid",
  "ownerId": "u_...",
  "draftId": "draft-uuid",
  "status": "active",
  "createdAt": "...",
  "updatedAt": "...",
  "roleMarkdown": {"roleId":"draft-editor","version":"1.0.0","checksum":"sha256:..."},
  "latestMarkdownKey": "users/u_.../chat/sessions/session-uuid/latest.md",
  "latestTurnNo": 3,
  "providerPolicyVersion": "2025-01",
  "provenanceSourceIds": ["source-1"],
  "archivedAt": null
}
```

초기 본문은 기존 Draft markdown을 복사하거나 immutable draft key를 참조한다. session별 latest markdown은 `chat/sessions/{sessionId}/latest.md`에 저장하고 optimistic concurrency로 갱신한다. `ownerId`는 요청 body가 아니라 현재 scope에서 설정한다.

#### Chat turn

S3 key: `users/{userId}/chat/sessions/{sessionId}/turns/{turnNo}.json`

```json
{
  "v": 1,
  "sessionId": "session-uuid",
  "turnNo": 3,
  "clientTurnId": "client-uuid",
  "userMessage": "문단을 더 간결하게 고쳐줘",
  "assistantMessage": "...",
  "inputMarkdownHash": "sha256:...",
  "outputMarkdownKey": "users/u_.../chat/sessions/session-uuid/turns/3.md",
  "status": "completed",
  "createdAt": "...",
  "completedAt": "...",
  "provider": "gemini",
  "model": "...",
  "cost": {"status":"registered","inputTokens":10,"outputTokens":20},
  "roleMarkdownVersion": "1.0.0",
  "provenanceSourceIds": ["source-1"]
}
```

저장하지 않는 것: API key, access token, 전체 시스템 prompt, 다른 사용자 ID, secret. 사용자 메시지와 assistant 결과는 기능상 필요하므로 사용자 prefix에 저장하되 ledger/provenance에는 원문을 복제하지 않는다.

#### Research / material / provenance

기존 `Research_Run`, `Info_Source`, summary 스키마를 유지하고 다음 additive field를 허용한다.

- run: `stage`, `terminalStatus`, `progressVersion`, `excludedCount`
- source: `sourceId`, `runId`, `sourceType`, `title`, `url`, `normalizedUrl`, `status`, `errorCode`, `retryable`, `collectedAt`, `provenance`
- provenance: `researchRunIds`, unique `sourceIds`, `segments`, provider/model/cache/cost metadata

저장 prefix는 기존 `metadata/research-runs/`, `metadata/info-sources/`, `metadata/research-summaries/`를 유지한다. Draft는 `generated-posts/{draftId}.md`와 sidecar를 유지하되 session chat은 `chat/` 아래에만 추가한다. Style profile은 `style-profile/`와 vector/raw-posts에 유지하고 research를 쓰지 않는다.

#### Provider_Policy / Cost_Ledger

```json
{
  "version": "2025-01",
  "defaultProvider": "gemini",
  "fallbackOrder": ["deepseek", "bedrock"],
  "providers": {
    "gemini": {"model":"...","freeQuota":{},"pricingRef":"...","stream":true,"privacy":"..."},
    "deepseek": {"model":"...","freeQuota":{},"pricingRef":"...","stream":true,"privacy":"..."},
    "bedrock": {"model":"...","pricingRef":"...","stream":false,"privacy":"..."}
  },
  "limits": {"dailyCalls": 10, "monthlyUsd": 1.0},
  "allowFallback": true
}
```

Cost ledger row에는 `provider`, `model`, `feature`, `calls`, `inputTokens`, `outputTokens`, `cacheHit`, `failureCode`, `priceStatus`, `estimatedUsd`만 저장한다. 과거 `models`, `researchByProvider`, `draftsByProvider` 블록은 `admin_usage.ledger_rows`로 읽어 기존 합계를 보존한다.

### API contracts

공통 응답은 `{data}` 또는 `{error:{code,message,retryable,requestId}}`이며 HTTP status는 `401 unauthorized`, `403 forbidden`, `404 not_found`, `409 conflict/idempotency`, `413 body_too_large`, `429 rate_limited|quota_exceeded`, `502 provider_error`, `504 timeout`, `500 internal_error`로 매핑한다.

- `run-research`: 기존 keyword/link/budget 요청에 `progress` capability와 `requestId`를 추가한다. 결과는 run, summary, sources, usage, terminal status를 반환한다.
- `list-research-runs`, `get-research-run`: 현재 사용자 prefix만 조회한다. 타인 ID는 `not_found`로 숨긴다.
- `generate-draft`: `researchRunIds`만 허용한다. `materialText`는 `bad_request`이다. 동기 응답과 streaming event schema는 같은 최종 result를 사용한다.
- `create-draft-session`, `get-draft-session`, `list-draft-sessions`, `send-chat-turn`, `resume-chat-turn`: 모든 sessionId는 현재 사용자 scope에서만 찾는다.
- `admin-cost-summary`: admin role만 허용하고 사용자별 집계와 unpriced 상태만 반환한다.
- `admin-gemini-key-*`: 기존 metadata 계약을 유지하며 secret은 절대 반환하지 않는다.

### Error mapping

- 존재하지 않거나 타인 소유인 run/source/draft/session: `not_found`로 통일해 존재 여부를 노출하지 않는다.
- Role_Markdown 오류: `configuration_error`, retryable false.
- provider quota/무료 한도: `quota_exceeded`, policy fallback 가능 여부를 함께 반환.
- provider network/timeout/schema: `provider_error` 또는 `provider_schema_invalid`, 허용된 fallback만 수행.
- stream 중단: 완료 저장물이 있으면 `completed_with_fallback`, 없으면 `stream_interrupted`.
- 중복 clientTurnId/draftRequestId: 기존 완료 결과 반환, 진행 중이면 `409 conflict`와 polling/stream URL 반환.
- unsafe URL/SSRF/잘못된 ID: `validation_error` 또는 `bad_request`.

### Migration and backward compatibility

1. 기존 Draft markdown, Draft history, Research_Run, Info_Source, summary, VOC, usage ledger는 삭제하거나 재작성하지 않는다.
2. `researchRunId` 단수 입력은 한시적으로 내부에서 `[researchRunId]`로 정규화할 수 있으나 응답은 `researchRunIds`로 통일한다.
3. `materialText`는 신규 UI에서 제거하고 신규 endpoint에서는 거부한다. 구버전 클라이언트가 남아 있는 기간에는 명시적인 호환 adapter가 request를 변환하지 않고 사용 중단 오류를 반환해 provenance가 숨은 user-input으로 생기지 않게 한다.
4. 기존 `generate-draft`의 동기 응답 shape는 유지하고 `status`, provider metadata, provenance를 additive로 추가한다.
5. 기존 Grant record와 action은 데이터 migration 없이 보존하되, member service authorization에서는 참조하지 않는다. Grant 관련 frontend action은 제거한다.
6. 기존 provenance에 잘못된 기본 source 수가 있더라도 새 `get-result`는 실제 sidecar source만 렌더링한다. sidecar가 없으면 빈 provenance로 간주한다.
7. 세션 migration은 자동으로 하지 않는다. 사용자가 기존 Draft에서 `create-draft-session`을 호출할 때만 session과 초기 turn을 만든다.
8. feature flag로 `CHAT_SESSION_ENABLED`, `DRAFT_STREAMING_ENABLED`, `GRANT_GATE_REMOVED`를 운영한다. flag가 꺼져도 기존 동기 Draft와 과거 데이터 조회는 유지한다.

## Correctness Properties

*속성은 모든 유효한 실행에서 유지되어야 하는 동작의 특징이다. 아래 속성은 요구사항을 자동화 테스트 가능한 형태로 표현하며, 외부 서비스의 실제 동작은 통합 테스트로 보완한다.*

### Property 1: 연구 진행은 단조롭고 하나의 종결 상태를 갖는다

For any valid Research_Run event sequence, stage index는 감소하지 않으며 terminal status는 `completed`, `partial`, `budget_exhausted`, `failed` 중 정확히 하나이고 terminal 이후 running event가 나타나지 않는다.

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5**

### Property 2: researchRunIds 선택은 순서와 소유권을 보존하고 중복을 제거한다

For any researchRunIds 입력 목록, 정규화 결과는 현재 사용자가 소유하고 검증된 ID만 첫 등장 순서로 최대 20개 포함하며 각 ID는 최대 한 번 나타난다.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5**

### Property 3: prompt와 provenance는 동일한 실제 재료 집합을 가리킨다

For any 유효한 연구 선택 집합, prompt 정보 영역에 포함된 source ID와 provenance의 source ID는 선택된 성공 source 집합의 부분집합이고, 선택하지 않은 run/source ID는 어느 쪽에도 나타나지 않는다.

**Validates: Requirements 3.4, 3.7, 5.1, 5.2, 5.3**

### Property 4: streaming과 fallback은 같은 최종 Markdown을 확정한다

For any provider output chunk sequence, 순서대로 연결한 streaming text와 동기 fallback의 final Markdown은 동일한 정규화 결과이며 저장된 Draft Markdown과 같다.

**Validates: Requirements 4.2, 4.3, 4.4, 4.5**

### Property 5: provenance source는 중복되지 않고 출처 유형을 속이지 않는다

For any provenance record, source ID는 unique하고 `fact` segment만 검증된 source ID를 참조하며 `generated`, `unverified`, `user-input` segment에는 source link가 없다.

**Validates: Requirements 5.2, 5.5, 6.7, 6.8**

### Property 6: Draft_Session turn 순서와 최신 본문은 일관된다

For any valid sequence of completed chat turns, turn number는 1부터 증가하고 latest Markdown은 마지막 completed turn의 output이며 재조회 순서와 무관하게 같은 상태를 반환한다.

**Validates: Requirements 6.2, 6.3, 6.4, 6.5**

### Property 7: 동일 표시 내용은 결과 탭에서 한 번만 렌더링된다

For any Markdown과 material display text, 정규화한 두 텍스트가 같으면 렌더링 occurrence는 한 번이고, 다르면 본문 영역과 재료 영역이 각각 한 번씩 존재한다.

**Validates: Requirements 5.4, 6.7, 6.8**

### Property 8: provider policy는 quota와 fallback 순서를 넘지 않는다

For any provider failure/quota 조합, 호출 수와 토큰 합계는 policy 상한 이하이고 fallback은 허용된 순서에서 각 provider당 최대 한 번 실행되며 모든 provider가 차단되면 추가 호출하지 않는다.

**Validates: Requirements 8.2, 8.3, 8.4, 8.5, 8.6, 9.1**

### Property 9: secret과 원문 prompt는 저장·응답 경계를 넘지 않는다

For any provider 호출과 관리자 비용 조회 결과, API 응답·로그·provenance·Cost_Ledger·사용자별 metadata에는 API key, token, secret, 전체 system prompt가 포함되지 않는다.

**Validates: Requirements 8.8, 9.2, 9.5, 9.6**

### Property 10: 사용자 scope와 승인 기반 접근은 변조에 강하다

For any 두 활성 사용자 A/B와 요청 body의 임의 `userId`, `role`, `grantId`, A의 Session_Token으로 읽은 research/source/draft/chat/style/usage가 B의 응답에 나타나지 않으며 승인된 member는 grantId 없이 허용 action을 사용하고 미승인·비활성 계정은 거부된다.

**Validates: Requirements 2.2, 2.3, 6.6, 9.3, 10.1, 10.2, 10.5, 10.7, 11.2, 11.3**

## Error Handling

모든 handler는 access check 후 dispatch하고 예외를 공통 error shape로 변환한다. 내부 예외의 class, provider response, S3 key, secret은 사용자에게 반환하지 않는다. request ID는 응답과 서버 관찰 로그를 연결하지만 prompt와 본문을 식별 가능한 원문으로 기록하지 않는다.

연결 끊김은 취소로 간주하되 이미 저장된 source/Draft/완료 turn을 rollback하지 않는다. Draft 저장은 Markdown과 provenance sidecar의 순서를 보장하고 sidecar 실패 시 Draft를 `provenance_pending`으로 표시해 가짜 source를 보여주지 않는다. Chat turn은 output markdown 저장 후 turn metadata를 저장하며 metadata 저장 실패 시 idempotency 재시도로 복구한다.

Style profile과 research 자료는 서로 다른 prompt section과 S3 prefix를 사용한다. VOC action은 기존 `voc_store`와 소유권 검증을 거치며, 새 chat session이 VOC 데이터를 자동으로 읽지 않는다. unsafe URL은 기존 `research.validate_url`을 통과하지 못하면 fetch하지 않는다.

## Testing Strategy

PBT는 선택 정규화, 상태 머신, source/provenance 집합, chunk 등가성, turn invariant, provider quota, secret redaction처럼 순수 입력/출력 규칙에만 적용한다. Python backend는 Hypothesis를 사용하고 각 property는 최소 100회 실행한다. 테스트 주석은 다음 형식을 사용한다.

`Feature: ai-draft-development-chatbot, Property N: <property text>`

### Unit tests

- research progress reducer의 단계 단조성, terminal 중복, 연결 종료 상태.
- `researchRunIds` 순서 보존·중복 제거·20개 상한·잘못된 ID.
- source ID dedupe와 failed/skipped 제외.
- 재료 없는 provenance가 source count/sidecar를 만들지 않는지.
- Markdown/material 정규화와 결과 탭 중복 억제.
- chunk join, fallback final body, idempotency key.
- Draft_Session turn sequence와 최신 본문 선택.
- Role_Markdown checksum/version 및 필수 섹션 오류.
- provider policy quota, unregistered 가격, fallback 순서.
- secret redaction과 body identity field 무시.

### Property tests

각 Correctness Property마다 하나의 Hypothesis property test를 만들고 최소 100 examples로 실행한다. S3, 실제 provider, 네트워크는 fake store/fake adapter로 대체한다. PBT가 외부 AWS 서비스의 동작이나 UI 배치 자체를 검증하지 않도록 한다.

### Integration tests

- `handler.py` action dispatch와 표준 오류 mapping.
- A/B 사용자 Session_Token의 Research_Run, Info_Source, Draft, Draft_Session, style, usage 격리.
- 단일 run, 다중 run, partial/failed run, duplicate source, 재료 없음의 실제 S3 저장/조회.
- 기존 link research의 safe URL/SSRF, 3~5 link cardinality, cache, budget, provider partial failure.
- Gemini fake secret store 재사용, DeepSeek fake adapter, Bedrock fallback, Cost_Ledger와 `admin-cost-summary`.
- 가입 승인만 완료한 member의 research/style/draft/chat/VOC 접근과 미승인/비활성 차단.
- Grant 없이 동작하는 새 경로와 deprecated Grant action의 차단/호환 결과.
- VOC 작성·목록·상태·관리자 답변, 기존 Draft history, 과거 Cost_Ledger 집계 보존.

### Streaming/infrastructure tests

실제 운영 key 없이 fake streaming provider로 Function URL adapter가 순서대로 delta를 전달하는지 확인한다. Function URL/streaming을 사용할 수 없는 테스트에서는 동기 fallback이 동일한 최종 Markdown을 반환하는지 확인한다. Lambda timeout, provider timeout, 중간 연결 종료, S3 저장 실패를 각각 시뮬레이션한다. 실제 배포와 IAM 변경은 이 설계 단계에서 수행하지 않는다.

### UI tests

React Testing Library/Vitest로 다음을 검증한다.

- 연구 `준비/검색/출처 수집/요약/저장` 진행 표시와 event 없는 결정적 fallback.
- partial, budget exhausted, failed, 연결 끊김 및 재시도 상태.
- 여러 Research_Run의 +/− 선택, 순서 표시, duplicate 제거, `researchRunIds` 전송.
- `materialText` input과 request field가 없음.
- streaming delta 타이핑, sync fallback, 중단 사유와 마지막 본문 분리.
- 재료 없음 결과에서 provenance/source 영역 숨김, 실제 source만 표시, 새 Draft 선택 시 이전 state 초기화.
- 결과 탭 이름 `본문 디벨롭하기`, 다중 chat turn, provider 오류 후 본문/이력 보존.
- 관리자 탭은 계정·Gemini key·VOC 운영·전체 비용만 표시하고 일반 사용자 탭을 숨김.
- member에게 관리자/Grant 신청 UI가 없고 admin에게 일반 사용자 작업 탭이 없음.

### 첨부 증상 회귀 테스트

현재 증상을 고정하는 회귀 fixture를 별도로 둔다.

1. 연구 재료가 0개인 `generate-draft` 응답에 출처 6건이나 `사용한 글 재료` 안내가 나타나지 않는다.
2. Markdown과 research material이 동일할 때 결과 화면에서 두 번 표시되지 않는다.
3. `materialText`를 포함한 구형 요청은 새 계약에서 거부되고, 새 요청은 붙여넣기 영역을 렌더링하지 않는다.
4. 단일 run, 다중 run, 같은 source를 공유하는 run의 provenance source count가 실제 unique source 수와 같다.
5. streaming 미지원 provider와 Function URL 불가 환경이 빈 화면이 아니라 최종 Markdown 또는 명확한 fallback 상태를 표시한다.
6. 승인된 member가 `grantId` 없이 연구·초안·chat을 사용할 수 있고, body의 다른 userId/role/grantId 변조가 권한을 바꾸지 않는다.
7. 관리자 화면은 일반 사용자 style/research/draft/chat/VOC 작성 탭을 숨기고, 일반 사용자는 관리자 비용·key·계정 탭을 볼 수 없다.
8. 기존 VOC, 링크 Research_Run, S3 user prefix, style/research 분리, Draft history, 과거 Cost_Ledger가 변경되지 않는다.
