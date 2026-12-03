# Implementation Plan: research-admin-access-gemini

## Overview

이 계획은 `bugfix.md`와 `design.md`의 모든 구현 범위를 계약 분리, provider 파이프라인, Gemini 관리자·초안 권한, 비용 집계, 화면·회귀 검증으로 나눈다. 각 작업에는 파일 범위, 선행 작업, 검증 방법과 요구사항 참조를 포함한다.

## Task Dependency Graph

```text
1.1 탐색 재현
  ↓
2.1 보존 기준
  ↓
3.1 → 3.2 → 3.3
          ↘
4.1 → 4.2 → 4.3
          ↘       ↘
        5.1 → 5.2 → 6.1 → 6.2
                         ↘
                   7.1 → 7.2 → 7.3
                                  ↘
                         8.1 → 8.2 → 8.3
```

```json
{
  "waves": [
    {"id": 1, "tasks": ["1.1"]},
    {"id": 2, "tasks": ["2.1"], "dependsOn": ["1.1"]},
    {"id": 3, "tasks": ["3.1", "3.2", "3.3"], "dependsOn": ["2.1"]},
    {"id": 4, "tasks": ["4.1", "4.2", "4.3"], "dependsOn": ["3.1", "3.2", "3.3"]},
    {"id": 5, "tasks": ["5.1", "5.2"], "dependsOn": ["3.1", "4.1", "4.2"]},
    {"id": 6, "tasks": ["6.1", "6.2"], "dependsOn": ["5.1", "5.2"]},
    {"id": 7, "tasks": ["7.1", "7.2", "7.3"], "dependsOn": ["4.2", "6.1", "6.2"]},
    {"id": 8, "tasks": ["8.1", "8.2", "8.3"], "dependsOn": ["3.3", "4.3", "5.2", "6.2", "7.3"]}
  ]
}
```

- 1.1과 2.1은 구현 전에 완료한다.
- 3.1~4.3은 연구 계약과 provider 실행의 기반이다.
- 5.1~7.3은 3.x/4.x 결과와 서버 권한 경계를 전제로 한다.
- 8.x는 모든 구현 작업의 최종 통합·회귀 검증이다.

## 작업 원칙

- 모든 작업은 이 문서에 정의된 선행 작업이 완료된 뒤 수행한다.
- 실제 운영 Gemini 키, 외부 SerpApi/Brave/Gemini 호출, 배포, push, IAM 변경은 수행하지 않는다. 테스트에서는 주입된 fake provider와 fake secret store만 사용한다.
- 구현 전 탐색 테스트는 현재 코드에서 버그를 재현해야 하며, 구현 후에는 같은 테스트를 수정 없이 다시 실행한다.
- 백엔드 테스트 명령은 `cd backend; python -m pytest -q`를 사용하고, 범위가 지정된 검증은 해당 테스트 파일을 인자로 전달한다. 프론트엔드 테스트는 `cd frontend; npm test -- --run`, 타입·빌드는 `cd frontend; npm run build`를 사용한다.

## Tasks

## 1. 버그 조건 탐색 테스트 작성 및 재현

- [x] 1.1 **Property 1: Bug Condition** - 키워드 연구 계약 혼용과 첨부 화면 오류 재현
  - **목적**: 수정 전에 `sourceType is invalid`, `summary output could not be parsed`, Google AI Overview 수집 실패가 하나의 키워드 전용 실행에서 어떻게 발생하는지 고정한다.
  - **파일 범위**: 신규 `backend/tests/test_keyword_research_bug_condition.py`, 필요 시 `backend/tests/conftest.py` fixture만 추가한다.
  - **선행 작업**: 없음.
  - **구현 내용**:
    - `{"keyword": "제주 여행 준비물", "links": []}`와 `links` 생략 입력을 각각 실행해 VOC/sourceType 또는 레거시 링크 계약으로 들어가는지 확인한다.
    - 원시 provider 결과에 `sourceId`가 없고 legacy summary schema를 전달해 parser 오류 또는 근거 없는 결과가 발생하는지 확인한다.
    - SerpApi key 없음, AI Overview 없음, 요청 예외를 각각 fake 응답으로 재현하고 Brave 성공 결과가 보존되지 않는 현재 동작을 기록한다.
    - 첨부 화면의 세 오류에 대해 예외 코드, 응답 메시지, 저장된 source/partial 결과 여부를 counterexample로 기록한다.
    - member가 본문에 `role=admin`, 다른 `userId`를 넣어 admin cost/key action을 호출하는 현재 방어 상태도 재현한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_keyword_research_bug_condition.py`.
  - **기대 결과**: 수정 전 테스트는 버그를 입증하는 실패 또는 결함 상태를 기록해야 하며, 테스트 자체가 성공하도록 현재 구현을 완화하지 않는다.
  - _Bug_Condition: 비어 있지 않은 keyword와 links 생략/빈 배열이 VOC·link 계약, 비정규화 provider 결과, 잘못된 summary schema 또는 provider-specific status 없는 AI Overview 경로를 통과하는 경우._
  - _Expected_Behavior: `contractType=keyword-research`, `Info_Source` 정규화, keyword-material parser, 부분 결과·실패 원인 보존._
  - _Requirements: 1.1, 1.3, 1.5, 1.6, 1.7, 1.9_

## 2. 보존 기준 테스트 작성

- [x] 2.1 **Property 2: Preservation** - 기존 VOC·링크 연구·Grant·S3 격리 보존
  - **목적**: 수정 전 정상 동작을 관찰하고 구현 후에도 동일하게 유지되는 기준을 만든다.
  - **파일 범위**: 신규 `backend/tests/test_research_admin_preservation.py`, 기존 `backend/tests/test_contracts.py`, `test_research.py`, `test_grant_gate.py`, `test_user_isolation_property.py`, `test_voc_handler_integration.py`의 fixture·assertion 보강 범위.
  - **선행 작업**: 1.1.
  - **구현 내용**:
    - 허용·비허용 VOC `sourceType`, 사용자별 VOC create/list/update/admin reply의 현재 결과를 관찰한다.
    - 기존 3~5개 링크, 0~5개 내부 helper, unsafe URL/SSRF, 링크 일부 실패, cache hit/miss, `CostBudgetEvaluator` 결과를 고정한다.
    - 승인·만료·타인 소유 Bedrock Grant와 provider 미선택 draft의 결과를 고정한다.
    - Session_Token의 `ctx.user_id`로 S3 user prefix, research/source/draft/style/usage 격리가 유지되는지 확인한다.
    - 기존 VOC·링크 연구·S3 격리·스타일/초안 흐름의 baseline snapshot을 저장하되 비밀값과 원문 prompt는 저장하지 않는다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_research_admin_preservation.py tests/test_contracts.py tests/test_research.py tests/test_grant_gate.py tests/test_user_isolation_property.py tests/test_voc_handler_integration.py`.
  - **기대 결과**: 수정 전 보존 테스트는 모두 통과해야 한다.
  - _Preservation: Bug_Condition이 아닌 VOC, 기존 링크 Research_Run, Bedrock Grant, 사용자 prefix, 스타일·초안·VOC 게시판은 F와 F'가 같아야 한다._
  - _Requirements: 2.2, 2.3, 2.15, 2.16, 3.1, 3.2, 3.3, 3.5, 3.6, 3.9, 3.10_

## 3. 연구 입력·출처·요약 계약 구현

- [x] 3.1 연구 요청 계약과 저장 source type 분리
  - **파일 범위**: `backend/contracts/research.py`, `backend/contracts.py`, `backend/handler.py`, `backend/voc_store.py`.
  - **선행 작업**: 1.1, 2.1.
  - **구현 내용**:
    - `classify_research_request`와 keyword/link 계약 validator를 추가한다. keyword 1~80자이며 links가 없거나 빈 배열이면 `keyword-research`로 판정하고 VOC `sourceType`을 요구하지 않는다.
    - 기존 `Primary_Link_Set`의 안전한 URL/SSRF와 기존 3~5개 호출 cardinality를 별도 validator로 유지한다.
    - VOC `sourceType` 검증은 VOC 경계에 남기고 keyword 입력을 VOC 저장소에 저장하지 않는다.
    - 저장용 `sourceType`에 `google-ai-overview`, `gemini-web`, `gemini-ai-overview`를 추가하되 `keyword-research`는 source type으로 사용하지 않는다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_contracts.py tests/test_handler.py tests/test_keyword_research_bug_condition.py`.
  - _Bug_Condition: keyword-only 요청을 VOC/link 전용 계약으로 해석하는 조건._
  - _Expected_Behavior: 계약 판정 결과와 source 저장 계약을 분리하고 `sourceType is invalid`를 반환하지 않는다._
  - _Requirements: 2.1, 2.2, 2.3, 3.3, 3.9_

- [x] 3.2 `Info_Source` validator와 provenance 모델 추가
  - **파일 범위**: `backend/contracts/research.py`, `backend/research.py`, `backend/research_store.py`.
  - **선행 작업**: 3.1.
  - **구현 내용**:
    - 성공 source에는 `sourceId`, `sourceType`, `title`, URL 또는 provider reference, `query`, `collectedAt`, `status`, `sourceLabel`을 요구한다.
    - 실패·skipped source도 `query`, provider, status, collectedAt, errorCode/errorMessage, retryable을 보존하도록 허용한다.
    - provider, model/endpoint, 실행 순서, fallback, cache, URL/title을 `provenance`에 기록한다.
    - 저장 순서를 source → summary → run으로 유지하고 acting user와 run owner를 모두 검증한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_research.py tests/test_research_store.py tests/test_research_summary.py`.
  - _Requirements: 2.4, 2.5, 3.7, 3.8_

- [x] 3.3 키워드 material summary parser와 부분 결과 보존
  - **파일 범위**: `backend/research.py`, `backend/handler.py`, `backend/research_store.py`.
  - **선행 작업**: 3.2.
  - **구현 내용**:
    - `run_keyword_research`가 `summarySchema=keyword-material-v1`와 `parse_material_output`을 명시적으로 사용하도록 한다.
    - `overview`, `sections.points`, `titleIdeas`, `keywords`, `facts`, `generatedInterpretation`, `unverified` 및 각 source ID를 검증한다.
    - JSON fence/앞뒤 설명을 안전하게 추출하고 malformed JSON은 `summary_parse_failed`, 없는 source ID는 `summary_source_reference_invalid`으로 구분한다.
    - parser 실패가 수집 source와 partial summary를 삭제하지 않으며, 미검증 내용을 사실로 표시하지 않도록 한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_research_summary.py tests/test_research_handler_integration.py tests/test_keyword_research_bug_condition.py`.
  - _Requirements: 2.6, 2.7, 3.7, 3.8_

## 4. SerpApi·Brave·Gemini provider 정규화, fallback, 비용 제어

- [x] 4.1 provider adapter와 provider plan 구현
  - **파일 범위**: 신규 `backend/research_providers.py` 또는 기존 `backend/research.py` provider 모듈, `backend/handler.py`, `backend/research.py`.
  - **선행 작업**: 3.1, 3.2.
  - **구현 내용**:
    - SerpApi, Brave, `gemini-web`, `gemini-ai-overview` adapter를 provider plan으로 표현하고 기존 SerpApi/Brave 설정·결과 표시 계약을 유지한다.
    - provider별 성공·빈 응답·인증·quota·network·schema 오류를 `Info_Source`와 표준 오류 코드로 정규화한다.
    - Gemini는 명시적으로 활성화된 키워드 보완 provider일 때만 실행하며 동일 query를 무제한 재호출하지 않는다.
    - provider 실행 순서, fallback 여부, query, URL/title, model/endpoint를 provenance에 기록한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_research_providers.py tests/test_research.py tests/test_serp_ai_overview.py`.
  - _Requirements: 2.8, 2.9, 2.11, 2.12, 3.4, 3.8_

- [x] 4.2 fallback·캐시·비용 상한과 Gemini 출처 정책 구현
  - **파일 범위**: `backend/research_providers.py`, `backend/research.py`, `backend/handler.py`, `backend/research_store.py`, `backend/usage_meter.py`.
  - **선행 작업**: 4.1.
  - **구현 내용**:
    - query당 provider를 계획된 순서로 최대 한 번만 호출하고 fallback 비활성화·키 없음·quota 초과 등을 구분한다.
    - cache key에 keyword, provider plan, model, grounding, budget profile을 포함하고 cache hit도 provenance/usage에 기록한다.
    - `maxRequests`, `maxSearchCalls`, `maxInputChars`, `maxOutputTokens`, `maxEstimatedUsd` 검사 후 상한 도달 시 추가 호출을 차단한다.
    - Gemini가 URL/title을 반환하지 않으면 사실 source가 아닌 `unverified` 또는 `generatedInterpretation`으로만 반환한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_research_providers.py tests/test_usage_meter.py tests/test_keyword_research_bug_condition.py`.
  - **Property 3: Provider fallback, 비용 상한과 provenance** - 임의 provider chain과 실패 위치에 대해 query당 호출 횟수, fallback 순서, 상한, cache/provenance가 만족되어야 한다.
  - _Requirements: 2.8, 2.9, 2.10, 2.11, 2.12, 2.22, 3.4, 3.14_

- [x] 4.3 키워드 전체 실행 통합 및 첨부 세 오류 수정
  - **파일 범위**: `backend/handler.py`, `backend/research.py`, `backend/research_store.py`, 관련 계약 파일.
  - **선행 작업**: 3.3, 4.2.
  - **구현 내용**:
    - keyword request → provider chain → `Info_Source` 저장 → keyword-material summary → run 저장 응답을 연결한다.
    - `sourceType is invalid`는 계약 판정 단계에서 제거하고, `summary output could not be parsed`는 parser 오류 원인과 partial 결과로 대체한다.
    - Google AI Overview 실패를 `failed`/`skipped` source와 provider-specific control로 보존하며 Brave/SerpApi/Gemini 성공 source를 폐기하지 않는다.
    - 동일 테스트 fixture로 세 오류의 재현 테스트가 수정 후 통과하도록 한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_keyword_research_bug_condition.py tests/test_research_handler_integration.py tests/test_research_summary.py`.
  - _Requirements: 2.1, 2.4, 2.5, 2.6, 2.7, 2.9, 2.12_

## 5. Gemini key 관리자와 일반 사용자 초안 provider

- [x] 5.1 Gemini key 저장소·정책·관리자 action 구현
  - **파일 범위**: 신규 `backend/gemini_key_store.py`, 신규 `backend/gemini_policy.py`, `backend/handler.py`, `backend/access_controller.py`, `backend/contracts.py`.
  - **선행 작업**: 3.1, 4.1.
  - **구현 내용**:
    - `admin-gemini-key-status/register/rotate/disable` action을 추가하고 verified admin role을 서버에서 검증한다.
    - fake secret store 또는 암호화된 metadata 경계를 추상화하며 평문 key를 응답, 로그, 브라우저 저장소, source 본문에 기록하지 않는다.
    - 응답은 configured/status/createdAt/rotatedAt/lastUsedAt/keyFingerprint 등 비밀이 아닌 metadata만 반환한다.
    - register/rotate/disable audit와 오류에서도 key·prompt·원문을 제외한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_gemini_key_store.py tests/test_access_controller.py tests/test_new_action_auth_contract.py`.
  - _Requirements: 2.13, 2.18, 3.13, 3.14_

- [x] 5.2 초안 provider 선택과 Bedrock Grant 회귀 방지
  - **파일 범위**: `backend/drafting_engine.py`, `backend/handler.py`, `backend/gemini_policy.py`, `backend/usage_meter.py`, `backend/tests/test_drafting_provider_selection.py`.
  - **선행 작업**: 5.1, 4.2.
  - **구현 내용**:
    - `generate-draft`에 `draftProvider=bedrock|gemini`를 추가하고 미선택 시 기존 `ctx.tier`, Grant 만료·승인·소유 검증과 Bedrock 우선순위를 그대로 사용한다.
    - Gemini 선택 시 서버 보관 key, 정책, 사용자별 budget을 확인하고 서버가 key를 주입한다.
    - Gemini→Bedrock fallback은 `allowProviderFallback`와 정책이 모두 허용할 때만 수행하며 다른 사용자 key/Grant를 조회하지 않는다.
    - draft provenance에 provider/model/researchRunId/infoSourceIds/fact·generated·unverified/cache·cost만 저장하고 key와 원문 prompt는 저장하지 않는다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_drafting_provider_selection.py tests/test_drafting_engine_flow.py tests/test_draft_provenance.py tests/test_grant_gate.py`.
  - **Property 4: 관리자 비밀값·권한·초안 provider 격리** - body role/userId와 무관하게 Session_Token 권한만 따르고, member의 Gemini draft는 서버 key와 자기 prefix만 사용하며 provider 미선택은 Bedrock 기준선을 보존해야 한다.
  - _Requirements: 2.14, 2.15, 2.16, 2.21, 3.1, 3.5, 3.13, 3.14_

## 6. 관리자 화면 숨김과 서버 권한 경계

- [x] 6.1 관리자·일반 사용자 action 권한 검증
  - **파일 범위**: `backend/access_controller.py`, `backend/contracts.py`, `backend/handler.py`, 관련 auth/session 테스트.
  - **선행 작업**: 5.1, 5.2.
  - **구현 내용**:
    - admin key, 전체 비용, provider policy action을 `ADMIN_ONLY_ACTIONS`에 추가한다.
    - `ctx.user_id`와 verified role만 권한 근거로 사용하고 body의 role/loginId/userId/tab을 무시한다.
    - `mablop_admin`의 일반 사용자 작업 action과 member의 admin action을 각각 403으로 차단하되 기존 VOC 답변·Grant 관리 등 허용 action은 보존한다.
    - 모든 개인 조회는 `user_scope`에 묶고 관리자 전체 조회만 별도 handler에서 user index를 순회한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_access_controller.py tests/test_access_controller_auth.py tests/test_admin_gate_property.py tests/test_handler_auth.py`.
  - _Requirements: 2.18, 2.21, 3.1, 3.2, 3.9, 3.11_

- [x] 6.2 관리자 탭 숨김과 일반 사용자 화면 회귀
  - **파일 범위**: `frontend/src/App.tsx`, `frontend/src/views/AdminView.tsx`, `frontend/src/views/ResearchView.tsx`, `frontend/src/views/DraftingView.tsx`, 관련 frontend API/types/tests.
  - **선행 작업**: 6.1, 5.2.
  - **구현 내용**:
    - `isAdmin`이면 스타일 학습·글 재료 수집·초안·결과·목소리함 탭을 렌더링하지 않고 계정 관리·Gemini key·VOC 운영 게시판·전체 비용만 표시한다.
    - 직접 URL/state 주입은 서버 action 403으로 차단하고, member의 기존 로그인·research·draft·profile·VOC 탭은 유지한다.
    - 일반 사용자 초안 provider 선택 UI와 key 비노출 API 응답을 연결한다.
  - **검증 방법**: `cd frontend; npm test -- --run; npm run build`.
  - _Requirements: 2.14, 2.17, 2.18, 3.1, 3.11_

## 7. 비용 원장과 관리자 전체 월별 비용

- [x] 7.1 provider/model별 비용 원장과 가격 미등록 상태 구현
  - **파일 범위**: `backend/usage_meter.py`, 신규 `backend/admin_usage.py`, `backend/handler.py`.
  - **선행 작업**: 4.2, 6.1.
  - **구현 내용**:
    - provider/model별 calls, input/output tokens, cacheHits, failedCalls, pricingStatus, estimatedUsd, currency를 기록하고 기존 `models`, `research`, `liteDrafts` 문서를 backward-compatible하게 읽는다.
    - 가격 registry에 없는 모델은 `pricingStatus=unregistered`, `estimatedUsd=null`, `pricingNote`로 반환하고 0 USD로 합산하지 않는다.
    - `pricedTotalUsd`와 `unpricedUsage`를 분리하고 과거 원장을 가격표 변경으로 재작성하지 않는다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_usage_meter.py tests/test_admin_usage.py`.
  - _Requirements: 2.20, 2.22, 3.12, 3.14_

- [x] 7.2 관리자 월별 사용자별 비용·총합 API 구현
  - **파일 범위**: `backend/admin_usage.py`, `backend/handler.py`, `backend/access_controller.py`, `backend/tests/test_admin_usage.py`.
  - **선행 작업**: 7.1.
  - **구현 내용**:
    - `admin-cost-summary`의 month를 검증하고 사용자별 모델·호출·입출력 토큰·예상 비용·통화·산정 상태와 전체 totals를 반환한다.
    - `unpricedTotals`, `currency`, `empty`를 구분하며 실패 호출과 cache hit를 실제 호출 비용과 분리한다.
    - prompt, 원문, key, draft 내용은 응답에 포함하지 않고 admin 권한만 전체 집계에 허용한다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_admin_usage.py tests/test_access_controller.py tests/test_usage_meter.py`.
  - **Property 5: 월별 비용 집계와 가격 미등록 상태** - 임의 사용자·월·provider·model 원장에 대해 사용자 합계와 전체 합계가 일치하고 가격 미등록 비용이 0으로 은폐되지 않아야 한다.
  - _Requirements: 2.19, 2.20, 2.21, 2.22, 3.12, 3.14_

- [x] 7.3 관리자 비용 화면 연결
  - **파일 범위**: `frontend/src/views/AdminView.tsx`, `frontend/src/api.ts`, 관련 frontend types/tests.
  - **선행 작업**: 7.2, 6.2.
  - **구현 내용**:
    - 월 선택과 사용자별 행, 사용자 합계, 전체 합계, 가격 미등록, 빈 월, 실패, cache hit 상태를 표시한다.
    - 비밀값·prompt·원문을 요청하거나 렌더링하지 않고 API 403/일반 오류를 기존 스타일로 표시한다.
  - **검증 방법**: `cd frontend; npm test -- --run; npm run build`.
  - _Requirements: 2.17, 2.19, 2.20, 3.12, 3.14_

## 8. 전체 회귀·통합·검증

- [ ] 8.1 연구·provider·초안·권한 통합 검증
  - **파일 범위**: `backend/tests/test_research_handler_integration.py`, 신규 provider/key/admin usage 통합 테스트, `frontend/src/**/*.test.tsx`.
  - **선행 작업**: 3.3, 4.3, 5.2, 6.2, 7.3.
  - **검증 내용**:
    - keyword → provider chain → source → summary → run 전체 흐름과 부분 성공, fallback, cache, budget exhaustion을 fake provider로 검증한다.
    - admin key register/rotate/status/disable과 member 403, key 비노출을 검증한다.
    - member Gemini draft, key 없음, 정책 fallback, Bedrock Grant 보유/미보유를 검증한다.
    - VOC, 링크 연구, S3 user prefix, style/draft context 분리를 함께 검증한다.
  - **검증 방법**: `cd backend; python -m pytest -q`; `cd frontend; npm test -- --run; npm run build`.
  - _Requirements: 2.1~2.22, 3.1~3.14_

- [ ] 8.2 전체 property-based 회귀 검증
  - **파일 범위**: 신규 또는 기존 `backend/tests/test_research_admin_properties.py`, 관련 Hypothesis fixture.
  - **선행 작업**: 8.1.
  - **검증 내용**:
    - keyword 1~80자와 links 생략/빈 배열은 항상 keyword contract로 판정한다.
    - provider chain은 query당 최대 1회, fallback 순서, 비용 상한, provenance 보존을 지킨다.
    - 존재하지 않는 source ID는 사실에서 제거되어 unverified로 이동한다.
    - acting user와 body userId/role 조합에서 Session_Token 권한만 적용된다.
    - 비-keyword 입력은 기존 reference 동작과 동일하다.
  - **검증 방법**: `cd backend; python -m pytest -q tests/test_research_admin_properties.py`.
  - _Requirements: 2.1, 2.5, 2.10, 2.12, 2.18, 2.20, 3.1, 3.2, 3.11_

- [ ] 8.3 최종 체크포인트
  - **선행 작업**: 8.1, 8.2.
  - **검증 내용**:
    - 백엔드 전체 테스트와 프론트엔드 test/build가 통과한다.
    - 세 첨부 오류의 재현 테스트가 수정 후 통과하고, provider 실패·parser 실패·입력 계약 오류가 서로 구분된다.
    - 기존 VOC·링크 연구·S3 격리·스타일/초안·Bedrock Grant 회귀 테스트가 통과한다.
    - 실제 코드 변경 범위를 문서화하고 배포, push, IAM, 운영 key 교체를 하지 않았음을 확인한다.
  - **검증 방법**: `cd backend; python -m pytest -q`; `cd frontend; npm test -- --run; npm run build`.
  - **완료 조건**: 모든 테스트 통과, 비밀값 비노출 확인, 미등록 가격이 0원으로 표시되지 않음, 권한 경계와 사용자별 데이터 격리 확인.

## Notes

- 이 문서는 계획만 작성하며 실제 코드 수정, 배포, push, IAM 변경, 운영 Gemini key 교체를 수행하지 않는다.
- 외부 provider와 비밀 저장소는 fake adapter로 대체하고, 테스트 로그와 fixture에는 key·prompt·원문을 넣지 않는다.
- 설계의 `Property 1`은 버그 조건 탐색·수정 확인, `Property 2`는 기존 동작 보존, `Property 3~5`는 provider·권한·비용 불변식 검증에 사용한다.
