# research-admin-access-gemini 버그픽스 설계

## Overview

현재 `run-research`가 키워드 연구 요청을 기존 VOC `sourceType` 계약과 링크 연구 계약 사이에서 처리하면서 `sourceType is invalid`, `summary output could not be parsed`, Google AI Overview 실패가 서로 다른 단계의 오류인지 구분되지 않는다. 현재 `backend/handler.py`의 `_run_research`는 `keyword`와 0~5개 링크를 하나의 입력으로 받고, 키워드를 항상 Brave 검색과 SerpApi AI Overview 경로에 연결한다. `backend/contracts/research.py`의 `SOURCE_TYPES`도 `primary-link`, `web-search`, `voc`만 허용하므로 새 provider 결과를 안정적으로 표현할 계약이 없다.

수정은 세 계약을 분리하는 방향으로 진행한다.

- VOC 입력은 `voc_store`와 `contracts`의 기존 `sourceType` 검증을 그대로 유지한다.
- 링크 연구는 기존 `Primary_Link_Set`의 0~5개 선택 링크 규칙과 URL/SSRF 방어를 별도 계약으로 유지한다. 기존 링크 요청의 기존 cardinality가 3~5개인 호출자는 기존 화면·호출 계약을 그대로 사용한다.
- 키워드 연구는 `keyword-research` 입력 계약으로 판정하고, 링크가 없거나 빈 배열이어도 `sourceType`을 요구하지 않는다. 키워드 연구 결과는 provider별 상태를 가진 표준 `Info_Source`로 정규화한다.

Gemini 무료 API는 서버에 보관한 관리자 키로만 호출하는 선택적 provider다. SerpApi와 Brave를 대체하는 단일 무제한 호출이 아니라 provider별 비용 상한, 캐시, fallback 순서, provenance를 갖는 보완 경로로 설계한다. 일반 사용자는 Gemini 키를 보거나 전달하지 않고 초안 provider만 선택한다. 관리자는 서버 권한 검증 후 키 메타데이터와 비용 집계만 조회한다.

구현 범위는 설계된 코드·계약·테스트 변경까지이며, 배포, push, IAM 적용, 운영 키 교체는 포함하지 않는다.

## Glossary

- **Bug_Condition (C)**: 비어 있지 않은 키워드와 링크 없음/빈 배열의 요청이 VOC 또는 링크 전용 계약으로 검증되거나, provider 결과가 `Info_Source`로 정규화되지 않아 키워드 연구가 실패하는 조건이다.
- **Property (P)**: 키워드 요청은 `keyword-research`로 검증되고, 수집 결과·요약·실패 원인·출처가 보존되는 원하는 동작이다.
- **Preservation**: 기존 VOC/sourceType 검증, 링크 연구, Bedrock Grant, S3 사용자 prefix, 초안·스타일 분리, VOC 게시판을 변경하지 않는 조건이다.
- **Keyword_Research_Request**: `keyword`가 1~80자의 비어 있지 않은 문자열이고 `links`가 생략되거나 빈 배열인 요청이다. VOC의 `sourceType`을 포함하지 않는다.
- **Primary_Link_Set**: 기존 링크 연구 입력. 안전한 URL로 정규화되며 기존 3~5개 링크 화면/호출의 cardinality와 링크별 실패 보존을 유지한다.
- **Info_Source**: `sourceId`, `sourceType`, `title`, URL 또는 provider reference, `query`, `collectedAt`, `status`, `excerpt`, 오류 필드, `sourceLabel`, `provenance`를 가지는 사용자별 출처 레코드다.
- **Provider**: `serpapi`, `brave`, `gemini-web`, `gemini-ai-overview`, `primary-link`, `bedrock-summary`, `gemini-draft` 중 실제 외부 수집·생성 경로다.
- **Provider_Provenance**: provider, 모델/endpoint, 요청 검색어, 실행 순서, 호출 시각, fallback 여부, cache 여부, 반환 URL/제목을 기록한 메타데이터다.
- **Cost_Ledger**: 사용자·월·provider·모델별 호출 수, 입력/출력 토큰, 계산 상태, 예상 USD를 저장하는 원장이다.
- **acting user**: Session_Token 검증으로 얻은 `ctx.user_id`다. 요청 본문의 `userId`, `loginId`, `role`은 권한이나 저장 범위의 근거로 사용하지 않는다.

## Bug Details

### Bug Condition

키워드만 입력한 요청이 `handler._run_research`의 단일 경로를 통과하면서 VOC/sourceType 입력 검증, 링크 연구 결과, 검색 provider 결과, AI Overview 결과, 요약 parser의 계약이 섞인다. 그 결과 입력 계약 오류와 provider 실패, 요약 JSON 실패가 하나의 사용자 오류처럼 표시될 수 있다.

**Formal Specification:**

```text
FUNCTION isBugCondition(X)
  INPUT: X of type ResearchRequest
  OUTPUT: boolean

  RETURN X.keyword is a non-empty string of length 1..80
     AND (X.links is missing OR X.links is an empty array)
     AND (
       X is validated as VOC/sourceType input
       OR X is validated as a link-only input
       OR a provider result lacks normalized Info_Source fields
       OR summary parser receives a schema other than keyword-material schema
       OR Google AI Overview failure is returned without provider-specific status
     )
END FUNCTION
```

`sourceType is invalid`은 `keyword-research` 요청에 VOC 전용 `sourceType` 검사를 적용한 계약 오류다. `summary output could not be parsed`는 자료 수집 자체의 실패가 아니라 선택된 keyword-material 출력 schema가 아니거나 JSON/출처 ID 검증에 실패한 요약 단계 오류다. Google AI Overview 실패는 SerpApi 키 누락, 응답에 overview 없음, 요청 실패, quota/네트워크 오류 중 하나이며 Brave/Gemini의 성공 출처와 독립적으로 표시해야 한다.

### Examples

- `{ "keyword": "제주 여행 준비물", "links": [] }`가 VOC 레코드 검증으로 보내지면 `sourceType is invalid`이 된다. 수정 후 `contractType: "keyword-research"`로 확정되고 `sourceType` 없이 수집을 시작한다.
- SerpApi가 검색 결과를 반환했지만 `sourceId`와 `sourceType`이 없는 원시 mapping을 summary에 전달하면 현재 parser가 유효 출처를 찾지 못해 `summary output could not be parsed` 또는 근거 없는 결과가 된다. 수정 후 `web-search` 또는 `gemini-web` `Info_Source`로 먼저 저장한다.
- SerpApi key가 없거나 Google 결과에 AI Overview가 없을 때 전체 run을 실패로 처리하면 Brave 출처가 있어도 결과가 사라진다. 수정 후 `google-ai-overview` source를 `failed` 또는 `skipped`로 보존하고 `controls`에 `ai_overview_unavailable` 같은 코드를 남긴다.
- Gemini가 JSON 앞뒤에 설명을 붙이거나 존재하지 않는 source ID를 인용하면 자료 수집 출처는 유지하고 해당 point를 `unverified`로 내린다. 요약 실패 원인과 재시도 가능 여부도 보존한다.
- 일반 사용자가 `{ "action": "admin-cost-summary", "userId": "other" }`를 보내도 본문 userId는 무시하고 서버 role이 admin이 아니면 403을 반환한다.
- 가격표에 없는 Gemini 모델이 월 원장에 있으면 비용을 0원으로 합산하지 않고 `pricingStatus: "unregistered"`, `estimatedUsd: null`로 표시한다.

## Expected Behavior

### Preservation Requirements

**Unchanged Behaviors:**

- `contracts.research.SOURCE_TYPES`의 VOC 허용값과 `voc_store`의 사용자별 VOC 생성·조회·수정·관리자 답변 계약을 유지한다. 키워드의 provider sourceType을 VOC 레코드로 저장하지 않는다.
- 기존 링크 연구의 안전한 URL 정규화, SSRF 방어, 기존 3~5개 링크 호출의 cardinality, 링크별 실패 보존, cache와 `CostBudgetEvaluator`를 유지한다. 링크 요청에 keyword 규칙을 적용해 기존 링크 입력을 완화하지 않는다.
- `Session_Token`의 만료·credentials 변경 검증, 관리자 승인 모델, Bedrock Grant 승인·만료·소유자 검사를 유지한다. Gemini 키 등록은 Grant를 승인하거나 우회하지 않는다.
- `s3store.user_key`, `user_scope.current_user_id()`로 연구 run, summary, source, draft, style 자료를 사용자 prefix에 저장하고 다른 사용자의 자료를 반환하지 않는다.
- 연구 자료는 `RESEARCH_CONTEXT`에만 들어가고 Style_Profile, Vector_Index, Post_Chunk, raw-posts에 저장하지 않는다. 기존 초안 Markdown·이미지·draft history 연결을 유지한다.
- 기존 SerpApi/Brave를 설정한 사용자의 provider 계약과 결과 표시를 유지하고, Gemini 추가 때문에 provider를 자동으로 중복 호출하지 않는다.
- 출처가 확인된 사실과 모델 생성·미검증 내용을 기존 SourceLabel 원칙에 따라 구분한다. 실패한 출처와 성공한 출처를 함께 보존한다.

**Scope:**

Bug_Condition이 아닌 입력에는 기존 함수 `F`와 고정 함수 `F'`가 같은 동작을 해야 한다. 특히 VOC action, 기존 링크 research, Bedrock Grant action, VOC 게시판, 로그인, style learning, 기존 draft provider, 사용자별 조회는 변경하지 않는다. Frontend에서 관리자 탭을 숨겨도 일반 사용자의 정상적인 research·draft·profile 흐름은 계속 노출한다.

### Correct Expected Behavior

키워드 연구는 `contractType: "keyword-research"`로 판정하고, provider 단계마다 성공·실패·건너뜀을 `Info_Source`로 기록한다. 요약에는 keyword-material schema를 명시적으로 사용하며, 파싱 실패는 source와 부분 결과를 삭제하지 않는다. Gemini draft 선택은 서버 정책·키 보관·비용 상한을 통과한 경우에만 실행하며, 선택하지 않으면 기존 Bedrock 우선순위를 유지한다.

## Hypothesized Root Cause

1. **입력 계약 결합**: `handler._run_research`가 VOC, 링크, 키워드 입력을 하나의 dict로 처리하고 `sourceType`을 계약별로 판별하지 않는다. `contracts/research.py`의 `SOURCE_TYPES`는 저장 source type과 입력 계약을 구분하지 않는다.
2. **provider 결과 정규화 부족**: `research.collect_search_results`는 `web-search` source를 만들지만 `_collect_ai_overview`는 handler에서 별도 source를 만들고, Gemini source type·provider reference·provenance 필드가 없다. 서로 다른 결과가 같은 parser에 들어간다.
3. **요약 parser와 실행 schema 불일치**: `research.py`에는 `parse_summary_output`과 `parse_material_output`이 모두 있지만 호출부가 keyword 여부로만 선택한다. JSON 실패, source ID 불일치, `sections/points` 누락이 단계별 오류로 보존되지 않는다.
4. **AI Overview 단일 경로 의존**: `_collect_ai_overview`가 SerpApi만 호출하고 실패 원인을 구분하지 않는다. Brave/Gemini 웹 수집과 AI Overview 보완 경로의 순서·fallback·quota가 없다.
5. **관리자 경계 부족**: `access_controller.ADMIN_ONLY_ACTIONS`와 `handler.DISPATCH`에는 기존 관리자 action만 있고 Gemini key, 비용 전체 조회, provider 정책 action이 없다. 화면 탭 숨김만으로는 직접 action 호출을 차단할 수 없다.
6. **비용 모델의 범위 부족**: `usage_meter`는 acting user의 Bedrock `models`와 research 숫자만 기록하고 `_price_for`가 가격 미등록 모델을 0 USD로 처리한다. 관리자 전체 사용자 월별 집계 및 미산정 상태가 없다.
7. **Frontend 계약 고정**: `ResearchView.tsx`는 `GrantSelect`와 기존 keyword+links 요청만 전송하고, `App.tsx`는 admin이면 관리 탭만 추가한다. 관리자 전용 화면에서 일반 사용자 탭을 숨기고 provider/초안 선택 상태를 표시하는 정책이 없다.

## Correctness Properties

Property 1: Bug Condition - 키워드 계약 분리와 부분 결과 보존

_For any_ input where the bug condition holds (isBugCondition returns true), the fixed keyword research function SHALL classify the request as `keyword-research` without requiring VOC `sourceType`, normalize every provider result into an `Info_Source` with a valid source ID and provenance, use the keyword-material parser, and return collected sources, provider-specific failure controls, partial summary, and retryability without erasing successful data.

**Validates: Requirements 2.1, 2.4, 2.5, 2.6, 2.7, 2.9, 2.12**

Property 2: Preservation - 기존 계약과 데이터 격리

_For any_ input where the bug condition does NOT hold (isBugCondition returns false), the fixed function SHALL produce the same result as the original function, preserving VOC/sourceType validation, existing link research and URL safety, Bedrock Grant checks, user-prefix isolation, source labeling, style/draft separation, and VOC board behavior.

**Validates: Requirements 2.2, 2.3, 2.15, 2.16, 3.1, 3.2, 3.3, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10**

Property 3: Provider fallback, 비용 상한과 provenance

_For any_ keyword run with an enabled provider chain, the fixed pipeline SHALL invoke each provider at most once per configured query and only within `maxRequests`, `maxSearchCalls`, input/output token, and estimated-cost limits; it SHALL record provider order, cache hit, model, query, URL/reference, and failure class, and SHALL stop with explicit partial controls when the limit is reached.

**Validates: Requirements 2.8, 2.10, 2.11, 2.12, 2.22, 3.4, 3.14**

Property 4: 관리자 비밀값·권한·초안 provider 격리

_For any_ request to register, rotate, disable, inspect a Gemini key, view all-user costs, or invoke an admin-only action, the fixed backend SHALL authorize only the verified administrator role, never return or log the key, and SHALL reject a member regardless of body role/userId/tab. For any member draft provider selection, the server SHALL use only the server-stored key and policy-approved user's own research/draft scope, while a missing selection preserves the existing Bedrock Grant flow.

**Validates: Requirements 2.13, 2.14, 2.15, 2.16, 2.18, 2.21, 3.1, 3.11, 3.13, 3.14**

Property 5: 월별 비용 집계와 가격 미등록 상태

_For any_ month containing calls from any user, provider, or model, the administrator cost summary SHALL aggregate per user and overall calls, input tokens, output tokens, estimated cost, currency, and pricing status; an unknown price SHALL be represented as `unregistered` with `estimatedUsd: null` and SHALL not be silently added as zero, while no-data, failed, and cache-hit rows remain distinguishable.

**Validates: Requirements 2.19, 2.20, 2.22, 3.12, 3.14**

## Fix Implementation

### Changes Required

#### 1. 입력 계약과 source 계약 분리

**Files**: `backend/contracts/research.py`, `backend/research.py`, `backend/handler.py`

- `ResearchRequest` 판별/검증 함수를 추가한다. `keyword`가 1~80자이고 `links`가 없거나 빈 배열이면 `contractType=keyword-research`로 판정한다. `sourceType`은 keyword 입력에서 무시하거나 거부하되 VOC 검증으로 넘기지 않는다.
- 기존 링크 호출을 위한 `Primary_Link_Set` 검증을 별도 함수로 두고, 기존 UI/호출자가 사용하는 3~5개 링크 규칙과 현재 0~5개 내부 helper의 역할을 혼동하지 않도록 action version 또는 `contractType=link-research`를 저장한다.
- VOC `sourceType` 검증은 `voc_store` 경계에 남겨 `contracts.research.SOURCE_TYPES`를 입력 계약 판별에 재사용하지 않는다.
- 저장 source type을 `primary-link`, `web-search`, `google-ai-overview`, `gemini-web`, `gemini-ai-overview`, `voc`로 확장하고, `sourceType=keyword-research`는 source 레코드에 사용하지 않는다.
- `Info_Source` validator는 provider reference URL이 없는 실패 source도 허용하되 `query`, `provider`, `status`, `errorCode/errorMessage`, `collectedAt`를 요구한다. 성공 source는 URL 또는 provider reference 중 하나를 요구한다.

#### 2. 수집·요약 단계의 명시적 계약

**Files**: `backend/research.py`, `backend/handler.py`, `backend/research_store.py`, `backend/contracts/research.py`

- `run_keyword_research`를 추가해 primary links, configured web providers, Gemini web, AI Overview를 독립 stage로 실행한다. 각 stage 결과를 `normalize_info_source(raw, provider, query, run_id)`로 통일한다.
- 실행 결과에 `contractType`, `providerPlan`, `providerResults`, `controls`, `retryable`, `partial`, `usage`, `costControl`을 포함한다. controls에는 `sourceType_invalid`와 `summary_output_invalid`를 구분해 저장하지 않고, 입력 오류·provider 오류·parser 오류를 각각 명시한다.
- summary 호출 전에 `summarySchema=keyword-material-v1`를 설정하고 `parse_material_output`을 사용한다. `overview`, `sections.points`, `titleIdeas`, `keywords`, `facts`, `generatedInterpretation`, `unverified`와 source ID를 검증한다.
- JSON fence/앞뒤 설명은 안전하게 추출하되, 구조 오류·잘못된 JSON·없는 source ID는 `summary_parse_failed`, `summary_source_reference_invalid`로 보존한다. 수집 source는 삭제하지 않고 empty/partial summary를 저장한다.
- `research_store` 저장 순서를 source → summary → run으로 유지하고, partial/error 상태도 동일한 사용자 prefix에 원자적 계약으로 기록한다. 조회 시 acting user와 run owner를 모두 검증한다.

#### 3. SerpApi, Brave, Gemini provider 관계와 fallback

**Files**: 신규 `backend/research_providers.py`(또는 기존 `research.py` 내부 provider 모듈), `backend/handler.py`, `backend/research.py`

- provider 설정을 `providerPlan`으로 표현한다. 예: `[{name:"brave", role:"web-search"}, {name:"serpapi", role:"google-ai-overview"}, {name:"gemini-web", role:"web-search"}, {name:"gemini-ai-overview", role:"google-ai-overview"}]`.
- 기존 SerpApi/Brave 설정이 있으면 기존 결과와 사용자 설정을 유지한다. Gemini는 명시적으로 활성화된 키워드 보완 provider일 때만 실행하며 같은 query를 무제한 재호출하지 않는다.
- 기본 provider 실패 시 설정된 다음 provider를 query당 한 번만 실행한다. fallback 비활성화·키 없음·인증 실패·quota 초과·네트워크 실패·구조 오류를 `providerUnavailable`, `providerAuthFailed`, `providerQuotaExceeded`, `providerNetworkFailed`, `providerSchemaInvalid`로 분류한다.
- Gemini 무료 API는 승인된 무료 모델/grounding 경로와 서버의 `maxRequests`, `maxSearchCalls`, `maxInputChars`, `maxOutputTokens`, `maxEstimatedUsd`를 적용한다. 호출 전 budget evaluator가 검사하고 초과 시 추가 호출을 하지 않는다.
- 정규화 cache key에 keyword, provider plan, 모델, grounding 설정, budget profile을 포함하고, 같은 실행/동일 설정의 중복 provider 호출을 막는다. cache hit도 provenance와 usage에 기록한다.
- Gemini가 출처 URL/제목을 반환하지 않으면 생성 텍스트를 `unverified` 또는 `generatedInterpretation`으로만 표시하고 사실 source로 저장하지 않는다. Google AI Overview도 실제 반환된 overview만 성공 source로 표시한다.

#### 4. 관리자 Gemini key와 일반 사용자 초안 선택

**Files**: 신규 `backend/gemini_key_store.py`, `backend/gemini_policy.py`, `backend/handler.py`, `backend/access_controller.py`, `backend/drafting_engine.py`, `frontend/src/views/AdminView.tsx`, `frontend/src/views/DraftingView.tsx`, `frontend/src/api.ts`

- 신규 admin action을 `admin-gemini-key-status`, `admin-gemini-key-register`, `admin-gemini-key-rotate`, `admin-gemini-key-disable`로 정의한다. `ADMIN_ONLY_ACTIONS`에 추가하고 key 본문은 서버에서 secret store/암호화된 S3 metadata 경계로만 처리한다. 현재 저장 방식은 설계 단계에서 선택하되 평문 응답·로그·브라우저 localStorage에는 절대 기록하지 않는다.
- 등록/교체 응답은 `configured`, `status`, `createdAt`, `rotatedAt`, `lastUsedAt`, `keyFingerprint` 같은 비밀이 아닌 metadata만 반환한다. 오류와 audit log에도 key 값·prompt·원문을 넣지 않는다.
- 일반 사용자 action `generate-draft`에 `draftProvider: "bedrock" | "gemini"`를 추가한다. 선택하지 않으면 현재 `ctx.tier`, Grant 검증, Bedrock 우선순위를 그대로 따른다. Gemini 선택은 서버 policy, 키 active 상태, 사용자별 cost budget을 확인하고 서버가 key를 주입한다.
- Gemini 실패에서 Bedrock으로 fallback하는 것은 요청의 명시적 `allowProviderFallback`와 정책이 모두 허용할 때만 가능하게 한다. 다른 사용자의 key/Grant를 조회하지 않으며, Gemini 선택 때문에 Bedrock Grant 검사를 우회하지 않는다.
- Draft provenance에 provider, model, researchRunId, infoSourceIds, fact/generated/unverified 분류, cache/cost 상태를 저장하되 key와 원문 prompt는 저장하지 않는다.

#### 5. 관리자 화면 숨김과 백엔드 action 권한

**Files**: `frontend/src/App.tsx`, `frontend/src/views/AdminView.tsx`, `backend/access_controller.py`, `backend/contracts.py`, `backend/handler.py`

- `App.tsx`에서 `isAdmin`이면 일반 사용자 탭인 스타일 학습, 글 재료 수집, 초안 작성, 결과, 목소리함을 렌더링하지 않고 관리자 계정 관리, Gemini key, VOC 운영 게시판, 전체 비용만 표시한다. 직접 URL/상태 주입으로 view를 바꿔도 backend가 차단한다.
- 관리자 전용 action 목록에 key 관리, 전체 비용, 필요한 운영 게시판 action을 넣고, 일반 사용자의 admin action은 `ADMIN_REQUIRED` 403을 반환한다. `body.role`, `body.loginId`, `body.userId`, 탭 표시 여부는 권한 근거가 아니다.
- 관리자라도 일반 사용자 작업 action을 호출하면 `mablop_admin` 정책에 따라 403을 반환한다. 단, 운영에 필요한 VOC 답변/Grant 관리 등 기존 admin action은 보존한다.
- 모든 개인 조회는 `ctx.user_id`와 `user_scope`에 묶고, 관리자 전체 조회만 별도의 명시적인 admin handler가 user index를 순회한다.

#### 6. 비용 원장과 관리자 전체 비용

**Files**: `backend/usage_meter.py`, 신규 `backend/admin_usage.py`, `backend/handler.py`, `backend/access_controller.py`, `frontend/src/views/AdminView.tsx`, `frontend/src/api.ts`

- 기존 `usage_meter` 문서를 확장해 `provider`, `modelId`, `calls`, `inputTokens`, `outputTokens`, `cacheHits`, `failedCalls`, `pricingStatus`, `estimatedUsd`, `currency`를 기록한다. 기존 `models`, `research`, `liteDrafts` 필드는 backward-compatible하게 읽는다.
- 가격표는 provider/model별 registry로 분리하고 가격 미등록 시 `pricingStatus=unregistered`, `estimatedUsd=null`, `pricingNote`를 반환한다. 이를 0 USD로 누적하지 않고 `pricedTotalUsd`와 `unpricedUsage`를 별도 합계로 제공한다.
- `admin-cost-summary`는 `month`를 검증하고 사용자 index에서 각 사용자 prefix의 해당 월 원장을 읽어 `users[]`, `totals`, `unpricedTotals`, `currency`, `empty`를 반환한다. prompt, 원문, API key, draft 내용은 포함하지 않는다.
- 실패 호출은 `failedCalls`로, cache hit은 `cacheHits`로 분리하며 실제 provider 호출 토큰/비용과 혼동하지 않는다. 가격 등록 전후에 과거 원장을 재작성하지 않고 조회 시 현재 가격표와 산정 상태를 명시한다.

#### 7. 테스트와 회귀 방지 지점

**Files**: `backend/test_*.py`, `frontend/src/**/*.test.tsx`, 신규 provider/key/admin usage 테스트

- 기존 research URL/cardinality/cache, contracts VOC, access controller, Grant, usage meter, drafting, S3 isolation 테스트는 유지한다.
- 테스트 fixture는 외부 네트워크·실제 Gemini/SerpApi/Brave·실제 key를 사용하지 않고 주입된 provider와 fake secret store를 사용한다.
- 구현 전에 unfixed 기준으로 `sourceType` 오류, parser schema mismatch, AI Overview 실패의 counterexample을 고정하고, 수정 후 동일 테스트가 단계별 오류와 partial 결과를 확인하도록 한다.

## Testing Strategy

### Validation Approach

검증은 (1) 수정 전 버그 조건 counterexample 확인, (2) 키워드 fix checking, (3) `¬C(X)` preservation checking의 순서로 수행한다. 모든 테스트는 Lambda handler 경계와 저장 모델 경계를 통과시키되 외부 네트워크와 운영 비밀값은 mock으로 대체한다.

### Exploratory Bug Condition Checking

**Goal**: 수정 전 코드에서 계약 혼용과 결과 손실을 재현해 root cause를 확인한다.

**Test Plan**: `handler._run_research`, `contracts.research.validate_source`, `research.parse_material_output`, `_collect_ai_overview`를 현재 코드 상태에서 고정 fixture와 함께 호출하고 실패 단계와 저장 여부를 기록한다.

**Test Cases**:

1. `keyword`만 있고 `links=[]`인 요청이 VOC sourceType 검증에 들어가 `sourceType is invalid` 또는 계약 metadata 부재가 되는지 확인한다.
2. 검색 결과에 source ID가 없거나 summary가 legacy facts schema이면 `summary output could not be parsed`/근거 없는 fact가 발생하고 원본 source가 남지 않는지 확인한다.
3. SerpApi key 없음, overview 없음, 요청 예외를 각각 실행해 Brave 성공 source와 전체 run이 분리되지 않는지 확인한다.
4. Gemini provider가 malformed JSON, 잘못된 source ID, quota 오류를 반환하는 fixture로 parser/partial 결과가 구분되지 않는지 확인한다.
5. member가 본문 `role=admin`, 타인 `userId`로 admin key/cost action을 호출해 화면 숨김만으로는 방어되지 않는지 확인한다.

**Expected Counterexamples**:

- keyword 요청이 VOC/link schema로 검증된다.
- summary parser가 source ID 불일치와 JSON 오류를 같은 일반 오류로 처리한다.
- AI Overview 실패가 성공한 웹 출처까지 실패시킨다.
- 가격 미등록 모델이 0 USD로 합산된다.
- admin 탭을 숨겨도 직접 action 요청이 통과한다.

### Fix Checking

**Goal**: 모든 `isBugCondition(X)` 입력에서 계약, 출처, 부분 결과, provider/cost 상태를 올바르게 반환하는지 확인한다.

**Pseudocode:**

```text
FOR ALL input WHERE isBugCondition(input) DO
  result := run_keyword_research_fixed(input)
  ASSERT result.contractType == "keyword-research"
  ASSERT every successful provider result has normalized Info_Source and provenance
  ASSERT parser errors preserve sources and mark unverified/partial output
  ASSERT provider failures expose retryable and cost-control status
  ASSERT result does not contain a VOC sourceType validation error
END FOR
```

**Fix Test Cases**:

- 빈 링크 keyword 요청은 `keyword-research`로 성공 또는 명시적인 provider partial 결과가 된다.
- SerpApi 실패 후 Brave/Gemini fallback은 계획된 순서로 한 번만 실행되고 각 결과에 provider가 표시된다.
- Gemini 출처 URL이 없으면 사실로 표시하지 않고 `unverified`로 남긴다.
- malformed summary는 `summary_parse_failed`와 partial summary를 반환하며 수집 source를 삭제하지 않는다.
- Gemini key 등록/교체 응답·로그·브라우저 state에 secret 값이 없다.
- `admin-cost-summary`는 사용자별/전체 합계와 unregistered 가격 상태를 반환한다.

### Preservation Checking

**Goal**: `NOT isBugCondition(X)`에 대해 `F(X) = F'(X)`를 확인한다.

**Pseudocode:**

```text
FOR ALL input WHERE NOT isBugCondition(input) DO
  ASSERT original_function(input) == fixed_function(input)
  ASSERT original_data_scope(input) == fixed_data_scope(input)
  ASSERT original_grant_decision(input) == fixed_grant_decision(input)
END FOR
```

**Test Cases**:

1. 기존 VOC의 허용/비허용 `sourceType`과 사용자별 create/list/update/archive/admin reply를 비교한다.
2. 기존 링크 3~5개, unsafe URL, 링크 일부 실패, cache hit/miss, Bedrock Grant 승인/만료를 기존 fixture와 비교한다.
3. member가 다른 userId의 run, source, draft, style, usage를 요청하면 동일한 not-found/forbidden 격리를 확인한다.
4. draft provider 미선택은 기존 Bedrock Grant와 tier 결과를 유지하고, style context와 research context가 섞이지 않는지 확인한다.
5. 일반 사용자는 기존 탭과 로그인·profile·VOC 흐름을 유지하고, admin은 일반 작업 action을 직접 호출할 수 없는지 확인한다.
6. 비용 데이터가 없는 월, 실패 호출, cache hit, 가격 미등록 모델을 각각 빈 상태/실패/캐시/미산정으로 구분한다.

### Unit Tests

- `classify_research_request`가 keyword/link/VOC 입력을 분리하고 불필요한 `sourceType`을 요구하지 않는지 검증한다.
- `validate_info_source`가 provider reference, URL, 실패 source, source ID, query, provenance를 검증하는지 검증한다.
- `parse_material_output`이 JSON fence, malformed JSON, 없는 source ID, sections/points, facts/generated/unverified를 처리하는지 검증한다.
- provider adapter별 성공·빈 응답·인증 오류·quota·network·schema 오류와 fallback 한도를 검증한다.
- `CostBudgetEvaluator`가 requests/search calls/input/output/estimated USD 상한에서 추가 호출을 차단하는지 검증한다.
- key store가 등록·교체·비활성화 metadata만 반환하고 secret을 로그/응답에 넣지 않는지 검증한다.
- access controller가 verified admin만 key/전체 비용 action을 호출하게 하고 body role/userId를 무시하는지 검증한다.
- usage meter가 priced/unregistered/cached/failed를 올바르게 누적하고 기존 usage 문서를 읽는지 검증한다.

### Property-Based Tests

- 임의의 keyword 1~80자와 links 생략/빈 배열을 생성해 항상 `keyword-research`로 판정되고 VOC `sourceType` 오류가 발생하지 않는지 검증한다.
- 임의 provider chain과 실패 위치를 생성해 query당 provider 최대 1회, 설정된 fallback 순서, 비용 상한, provenance 보존을 검증한다.
- 임의의 source ID와 summary point를 생성해 존재하지 않는 ID가 사실에서 제거되고 `unverified`로 이동하는지 검증한다.
- 임의 사용자·월·provider·모델 원장을 생성해 관리자 집계의 사용자 합계와 전체 합계가 일치하고 unregistered 비용이 0으로 은폐되지 않는지 검증한다.
- 임의의 acting user와 body userId/role 조합을 생성해 데이터 조회·admin action 권한이 Session_Token의 role/userId만 따르는지 검증한다.
- 임의의 비-keyword 입력을 생성해 기존 VOC/link/Grant/prefix 동작이 고정된 reference implementation과 동일한지 검증한다.

### Integration Tests

- handler에서 keyword request → provider chain → `Info_Source` 저장 → keyword-material summary → run 저장 → 응답까지 전체 flow를 mock provider로 검증한다.
- SerpApi/Brave/Gemini 조합별 fallback, AI Overview 단독 실패, 부분 성공, cache hit, budget exhaustion을 검증한다.
- member의 Gemini draft 선택, key 없는 상태, 정책 fallback, Bedrock Grant 미보유/보유를 검증한다.
- admin key 등록/교체/상태 조회와 member 직접 action의 403, secret 비노출을 검증한다.
- 관리자 전체 월별 비용 화면의 사용자별 행, 총합, 빈 월, 실패·cache·가격 미등록 상태를 검증한다.
- `App.tsx`에서 admin 탭이 일반 사용자 탭을 숨기고 관리자 탭만 표시하며, member의 기존 화면과 연구·초안 흐름이 유지되는지 검증한다.
- 기존 VOC 게시판, Bedrock Grant, S3 user prefix, style/draft provenance 회귀 통합 테스트를 함께 실행한다.
