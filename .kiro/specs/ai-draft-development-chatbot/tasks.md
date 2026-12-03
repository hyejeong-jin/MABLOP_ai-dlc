# Implementation Plan: ai-draft-development-chatbot

## Overview

이 계획은 `requirements.md`와 `design.md`의 구현 범위를 사용자가 요청한 8개 순서로 나눈다. 먼저 현재 동작과 회귀 기준을 고정한 뒤 연구 재료 계약, 진행 UI와 초안 표시, 다중 턴 세션, 비용·provider 정책, Grant Gate 제거, 관리자 비용 화면을 단계적으로 연결한다. 모든 작업은 코드 작성·수정 또는 자동화 테스트에 한정하며, 이 문서 작성 단계에서는 실제 코드·배포·push·IAM 변경을 수행하지 않는다.

## 공통 작업 원칙

- 작업은 선행 작업이 완료된 뒤 수행한다.
- 테스트는 실제 외부 provider, 운영 Gemini key, AWS 쓰기, 배포, IAM을 사용하지 않고 fake provider·fake secret store·fake S3/store를 사용한다.
- 기존 `User_Prefix`, 링크 기반 Research_Run, VOC_Board, style/research 분리, Draft history와 과거 Cost_Ledger를 삭제하거나 재작성하지 않는다.
- streaming은 기존 동기 Lambda endpoint를 억지로 SSE로 바꾸지 않는다. 설계대로 별도 `stream-draft`/`stream-chat-turn` Function URL adapter를 capability 협상과 함께 추가하거나, 사용할 수 없을 때 deterministic synchronous fallback을 제공한다.
- 권한 근거는 검증된 `Session_Token`의 사용자 ID·역할·Account_Approval 상태만 사용한다. 요청 body의 `userId`, `role`, `grantId`는 권한 근거로 사용하지 않는다.
- 테스트 명령은 저장소 루트에서 실행하며, backend는 `python -m pytest -q`, frontend는 `npm test -- --run`과 `npm run build`를 사용한다.

## Tasks

- [ ] 1. 기준선 및 버그 재현 테스트 고정
  - [ ] 1.1 연구 진행·재료 수·materialText 회귀 기준 작성
    - 현재 연구 실행의 단계·종결 상태, 저장된 성공 출처 수와 사용량 요약을 관찰하는 fake store/provider fixture를 추가한다.
    - 재료가 없는 초안에서 임의 출처 6건이나 `사용한 글 재료`가 나타나는 현재 동작을 재현하고, `materialText`가 UI/request에 포함되는지 고정한다.
    - **파일 범위:** 신규 `backend/tests/test_draft_research_baseline.py`, 필요 시 `backend/tests/conftest.py`, `backend/research.py`, `backend/drafting_engine.py`의 테스트용 fixture 접근 범위만 변경한다.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_draft_research_baseline.py`
    - _선행 작업: 없음_
    - _요구사항 참조: 1.1~1.6, 3.6~3.7, 5.1~5.6, 12.1, 12.3_

  - [ ] 1.2 streaming·fallback·중단 회귀 기준 작성
    - fake provider가 delta를 반환하는 경우, streaming 미지원·Function URL 불가·중간 연결 종료·저장 실패를 각각 재현한다.
    - 누적 delta, 동기 완료 Markdown, 저장된 최종 Markdown의 차이를 기록하고 중복 요청 식별자와 retry 결과 기준을 고정한다.
    - **파일 범위:** 신규 `backend/tests/test_streaming_baseline.py`, 신규 또는 기존 `frontend/src/**/*.test.tsx`의 streaming fixture 범위, `backend/streaming_adapter.py`가 이미 존재할 때의 테스트 adapter 범위.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_streaming_baseline.py`; `cd frontend; npm test -- --run`
    - _선행 작업: 1.1_
    - _요구사항 참조: 4.1~4.6, 12.1, 12.4_

  - [ ] 1.3 Account_Approval·Grant Gate·비용 원장 기준선 작성
    - 승인 회원의 grant 유무별 연구·초안·chat 접근, 미승인·비활성 차단, body `grantId`/`role`/`userId` 변조 결과를 고정한다.
    - 기존 관리자 key metadata 보호, 과거 Cost_Ledger 집계와 unregistered 가격 상태, 관리자/member 탭 가시성 기준을 snapshot으로 만든다.
    - **파일 범위:** 신규 `backend/tests/test_access_cost_baseline.py`, 기존 `backend/tests/test_grant_gate.py`, `backend/tests/test_admin_usage.py`, `backend/tests/test_access_controller.py`, 관련 `frontend/src/**/*.test.tsx`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_access_cost_baseline.py backend/tests/test_grant_gate.py backend/tests/test_admin_usage.py backend/tests/test_access_controller.py`; `cd frontend; npm test -- --run`
    - _선행 작업: 없음_
    - _요구사항 참조: 8.6~8.8, 9.1~9.6, 10.1~10.7, 11.1~11.9, 12.5~12.6_

- [ ] 2. researchRunIds 다중 선택과 source dedupe/provenance 구현
  - [ ] 2.1 재료 선택 정규화와 소유권 검증 구현
    - `normalize_research_run_ids`로 문자열 ID만 허용하고 최대 20개, 첫 등장 순서, 중복 제거를 보장한다.
    - 현재 Session_Token의 사용자 prefix에서만 Research_Run을 조회하고 타인·조회 불가 run은 `excludedResearchRuns`에 사유와 `retryable`을 기록한다.
    - 성공 run의 summary와 성공 Info_Source만 정보 영역으로 전달하고 failed/skipped source는 제외한다.
    - **파일 범위:** `backend/drafting_engine.py`, `backend/research_store.py`, `backend/handler.py`, 관련 `backend/contracts*.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_material_selection.py backend/tests/test_research_store.py`
    - _선행 작업: 1.1_
    - _요구사항 참조: 2.1~2.5, 3.1~3.5, 3.7_

  - [ ]* 2.2 선택·소유권·전달 속성 테스트 작성
    - **Property 2: researchRunIds 선택은 순서와 소유권을 보존하고 중복을 제거한다.** Hypothesis로 임의 목록을 생성해 최대 20개, 첫 등장 순서, 검증된 소유자만 전달되는지 확인한다.
    - **Property 3: prompt와 provenance는 동일한 실제 재료 집합을 가리킨다.** 선택하지 않은 run/source가 prompt와 provenance 양쪽에 들어가지 않는지 확인한다.
    - 테스트 주석에 `Feature: ai-draft-development-chatbot, Property N:` 형식을 사용하고 각 속성을 최소 100회 실행한다.
    - **파일 범위:** 신규 `backend/tests/test_material_selection_properties.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_material_selection_properties.py`
    - _선행 작업: 2.1_
    - _요구사항 참조: 요구사항 3.1~3.8, 5.1~5.3; 설계 Property 2~3_

  - [ ] 2.3 source ID dedupe와 provenance 저장 구현
    - 여러 Research_Run에 같은 `sourceId`가 있을 때 첫 등장 source만 prompt와 provenance에 넣는다.
    - source title/domain/safe URL과 fact segment 연결을 보존하고 generated·unverified·user-input을 출처 링크로 가장하지 않는다.
    - 재료가 없으면 sidecar를 만들지 않거나 `sources: []`로 명시하며 source count를 생성하지 않는다.
    - **파일 범위:** `backend/drafting_engine.py`, `backend/research_store.py`, `backend/s3store.py`의 additive sidecar 저장 범위, `backend/handler.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_draft_provenance.py backend/tests/test_material_selection.py`
    - _선행 작업: 2.1_
    - _요구사항 참조: 3.4~3.8, 5.1~5.6, 11.5~11.7_

  - [ ] 2.4 materialText 제거와 generate-draft 계약 연결
    - 새 `generate-draft` 요청은 `researchRunIds`만 받도록 하고 `materialText`, 단수 `researchRunId`, 붙여넣기 재료를 신규 경로에서 거부하거나 설계의 명시적 구버전 호환 오류로 처리한다.
    - 정규화된 자료와 `excludedResearchRuns`를 prompt builder, Draft 저장, 응답 계약에 연결한다.
    - **파일 범위:** `backend/handler.py`, `backend/contracts.py`, `backend/drafting_engine.py`, `backend/prompt_builder.py`가 존재하면 해당 계약 범위.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_generate_draft_contract.py backend/tests/test_draft_provenance.py`
    - _선행 작업: 2.3_
    - _요구사항 참조: 3.3~3.7, 5.1~5.4, 12.1~12.3_

- [ ] 3. 연구 진행 UI와 초안 streaming/fallback 구현
  - [ ] 3.1 Research progress 이벤트와 결정적 UI fallback 구현
    - 연구 pipeline을 `preparing → searching → collecting_sources → summarizing → saving → terminal` 상태 머신으로 노출하고 단계 역행·terminal 이후 이벤트를 막는다.
    - 이벤트가 없으면 요청 전·응답 수신·source/summary 수신·저장 경계만으로 오해를 유발하지 않는 결정적 표시를 제공한다.
    - 연결 종료 시 마지막 확인 단계, 오류, `retryable`, `control`을 표시하고 저장된 성공 source는 삭제하지 않는다.
    - **파일 범위:** `backend/research.py`, `backend/handler.py`, `backend/research_store.py`, `frontend/src/api.ts`, `frontend/src/views/ResearchView.tsx` 또는 현재 연구 화면 파일.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_research_progress.py`; `cd frontend; npm test -- --run`
    - _선행 작업: 1.1, 2.1_
    - _요구사항 참조: 1.1~1.6, 2.1~2.5, 12.1, 12.4_

  - [ ]* 3.2 연구 진행 단조성 속성 테스트 작성
    - **Property 1: 연구 진행은 단조롭고 하나의 종결 상태를 갖는다.** 임의의 유효 이벤트 시퀀스에서 stage index가 감소하지 않고 `completed|partial|budget_exhausted|failed` 중 하나로만 종료되는지 검증한다.
    - **파일 범위:** `backend/tests/test_research_progress_properties.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_research_progress_properties.py`
    - _선행 작업: 3.1_
    - _요구사항 참조: 요구사항 1.1~1.6; 설계 Property 1_

  - [ ] 3.3 별도 streaming endpoint와 deterministic fallback 구현
    - 기존 동기 `generate-draft`/`send-chat-turn` 계약은 완성 JSON 기준선으로 유지하고, 별도 `stream-draft`/`stream-chat-turn` Function URL adapter에서 Session_Token, CORS allowlist, request id와 idempotency를 검증한다.
    - backend와 provider가 모두 `supports_stream`일 때만 delta를 순서대로 전송하며, 미지원·Function URL 불가 시 동기 완료 결과를 사용한다.
    - 중간 stream 종료 시 저장된 완료 결과가 있으면 `completed_with_fallback`, 없으면 `stream_interrupted`와 재시도 가능 여부를 반환한다.
    - **파일 범위:** 신규 `backend/streaming_adapter.py`, `backend/streaming_handler.py` 또는 기존 Lambda entry point의 streaming 범위, `backend/drafting_engine.py`, `backend/chat_service.py`, frontend API/타입 파일.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_streaming_adapter.py backend/tests/test_draft_streaming.py`; `cd frontend; npm test -- --run`
    - _선행 작업: 1.2, 2.4_
    - _요구사항 참조: 4.1~4.6, 6.4, 12.1, 12.4_

  - [ ]* 3.4 streaming 등가성 속성 테스트 작성
    - **Property 4: streaming과 fallback은 같은 최종 Markdown을 확정한다.** 임의 chunk sequence의 join, 동기 fallback 결과, 저장 Draft를 정규화해 동일함을 검증한다.
    - **파일 범위:** `backend/tests/test_streaming_properties.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_streaming_properties.py`
    - _선행 작업: 3.3_
    - _요구사항 참조: 요구사항 4.2~4.5; 설계 Property 4_

- [ ] 4. 결과 탭을 `본문 디벨롭하기`로 바꾸고 Draft_Session/chat turns/role markdown 연결
  - [ ] 4.1 Draft_Session 저장·조회와 다중 turn service 구현
    - 기존 Draft를 시작 문서로 연결하고 `create-draft-session`, `get-draft-session`, `list-draft-sessions`, `send-chat-turn`, `resume-chat-turn` 계약을 추가한다.
    - 사용자 prefix의 `chat/sessions`와 turn 저장을 사용하고 owner, turn sequence, 최신 Markdown, idempotency를 서버에서 검증한다.
    - 완료된 turn만 저장하며 provider 오류 시 사용자 메시지·이전 본문·대화 이력을 보존한다.
    - **파일 범위:** 신규 `backend/chat_service.py`, `backend/draft_session_store.py`, `backend/handler.py`, `backend/s3store.py`의 chat prefix 범위.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_draft_session.py backend/tests/test_chat_handler.py`
    - _선행 작업: 2.4, 3.3_
    - _요구사항 참조: 6.2~6.6, 6.9, 9.3, 11.3, 11.9_

  - [ ] 4.2 Role_Markdown loader와 session metadata 연결
    - `backend/prompts/role_markdown/v1.md`를 기본으로 읽고 `roleId`, version, checksum, 필수 섹션을 검증한다.
    - 읽기 실패·checksum 불일치·필수 섹션 누락은 `configuration_error`로 중단하고, session/turn에는 version/checksum만 저장한다.
    - 사용자 입력 경로가 임의 prompt나 secret을 role 문서 경로로 결정하지 못하도록 allowlist와 선택적 설정 object 경계를 적용한다.
    - **파일 범위:** 신규 `backend/role_markdown_loader.py`, 신규 `backend/prompts/role_markdown/v1.md`, `backend/chat_service.py`, 관련 계약·테스트 파일.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_role_markdown.py`
    - _선행 작업: 4.1_
    - _요구사항 참조: 7.1~7.4, 6.5_

  - [ ] 4.3 결과 UI와 role markdown 렌더링 연결
    - 결과 탭을 `본문 디벨롭하기`로 표시하고 최신 본문, 사용자/assistant turn 순서, streaming/fallback 상태와 오류를 표시한다.
    - 새 Draft 조회·선택 때 이전 provenance/source count/material panel 상태를 초기화한다.
    - Markdown 본문과 재료 표시 텍스트가 같으면 한 번만 표시하고, 다르면 본문과 `사용한 글 재료`를 구분한다.
    - **파일 범위:** `frontend/src/App.tsx`, `frontend/src/views/DraftingView.tsx` 또는 결과 화면 파일, `frontend/src/api.ts`, frontend 타입·테스트 파일.
    - **테스트/검증 명령:** `cd frontend; npm test -- --run; npm run build`
    - _선행 작업: 3.3, 4.1_
    - _요구사항 참조: 5.3~5.6, 6.1~6.9, 12.3~12.4_

  - [ ]* 4.4 Draft_Session 순서와 Markdown 중복 억제 속성 테스트 작성
    - **Property 6: Draft_Session turn 순서와 최신 본문은 일관된다.** 저장·재조회 순서가 달라도 turn number와 최신 완료 Markdown이 일치하는지 검증한다.
    - **Property 7: 동일 표시 내용은 결과 탭에서 한 번만 렌더링된다.** 정규화 텍스트가 같을 때 occurrence가 1이고 다를 때 두 영역이 존재하는지 검증한다.
    - **파일 범위:** `backend/tests/test_draft_session_properties.py`, `frontend/src/**/*.test.tsx`의 렌더링 속성 fixture.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_draft_session_properties.py`; `cd frontend; npm test -- --run`
    - _선행 작업: 4.3_
    - _요구사항 참조: 요구사항 6.2~6.8; 설계 Property 6~7_

- [ ] 5. 저비용 provider 정책과 Gemini key 경계·DeepSeek·quota/fallback/cost ledger 구현
  - [ ] 5.1 provider policy와 adapter capability 구현
    - Gemini를 기존 관리자 key 저장소/상태·register·rotate·disable 경계에서 서버 측으로만 읽고, 정책에 모델·무료 한도·단가·지역·개인정보 조건·stream 지원 여부를 기록한다.
    - 선택적 DeepSeek adapter와 기존 Bedrock adapter를 표준 `ProviderResult`로 연결하고 비용 최우선 기본 provider와 명시적 fallback 순서를 구성한다.
    - API key는 브라우저·응답·로그·prompt·provenance에 반환하지 않는다.
    - **파일 범위:** `backend/gemini_key_store.py`, `backend/gemini_policy.py`, 신규 `backend/provider_policy.py`, `backend/provider_adapters.py` 또는 기존 drafting provider 모듈, `backend/drafting_engine.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_provider_policy.py backend/tests/test_gemini_key_store.py backend/tests/test_drafting_provider_selection.py`
    - _선행 작업: 3.3, 4.1_
    - _요구사항 참조: 8.1~8.5, 8.8, 9.1~9.5_

  - [ ] 5.2 quota·fallback·가격 미등록 비용 ledger 구현
    - 일/월 quota, 호출·토큰 비용 상한을 검사하고 초과 시 정책상 허용된 다음 provider를 provider별 최대 한 번만 호출한다.
    - 호출 수, 입출력 토큰, cache hit, 실패, price status, 추정 비용을 기록하며 미등록 가격은 `unregistered`와 사유로 남기고 0으로 합산하지 않는다.
    - 무제한 재호출을 막고 모든 provider 차단 시 retryable 여부와 정책 사유를 표준 오류로 반환한다.
    - **파일 범위:** `backend/usage_meter.py`, `backend/admin_usage.py`, `backend/gemini_policy.py`, `backend/provider_policy.py`, `backend/handler.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_usage_meter.py backend/tests/test_provider_quota.py backend/tests/test_admin_usage.py`
    - _선행 작업: 5.1_
    - _요구사항 참조: 8.2~8.7, 9.5~9.6, 11.8_

  - [ ]* 5.3 provider 비용·secret redaction 속성 테스트 작성
    - **Property 8: provider policy는 quota와 fallback 순서를 넘지 않는다.** 임의 실패/quota 조합에서 상한·순서·최대 호출 횟수를 검증한다.
    - **Property 9: secret과 원문 prompt는 저장·응답 경계를 넘지 않는다.** API 응답, 로그, provenance, ledger와 사용자 metadata에 key/token/secret/전체 system prompt가 없는지 검증한다.
    - **파일 범위:** `backend/tests/test_provider_policy_properties.py`, `backend/tests/test_secret_redaction.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_provider_policy_properties.py backend/tests/test_secret_redaction.py`
    - _선행 작업: 5.2_
    - _요구사항 참조: 요구사항 8.2~8.8, 9.2~9.6; 설계 Property 8~9_

  - [ ] 5.4 초안·chat provider와 비용 ledger 통합
    - `generate-draft`와 `send-chat-turn`이 provider policy를 사용하고 provider/model/feature/cost status만 provenance·turn metadata에 연결하도록 wiring한다.
    - stream 지원 여부와 fallback 사용 여부를 응답에 표시하되 key와 원문 prompt는 저장하지 않는다.
    - **파일 범위:** `backend/drafting_engine.py`, `backend/chat_service.py`, `backend/handler.py`, `backend/usage_meter.py`, `backend/admin_usage.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_drafting_provider_selection.py backend/tests/test_chat_provider.py backend/tests/test_usage_meter.py`
    - _선행 작업: 5.2, 4.1_
    - _요구사항 참조: 4.2~4.6, 6.4~6.5, 8.3~8.7, 9.1~9.6_

- [ ] 6. 회원 서비스 경로에서 Bedrock Grant Gate·GrantSelect·token UI/action 제거
  - [ ] 6.1 Access_Controller를 Account_Approval 기반으로 단순화
    - 연구·style·draft·chat·VOC 진입에서 `requires_grant`, `check_grant`, `grant_service`, `BEDROCK_ACTIONS` gate를 제거한다.
    - active 승인 계정과 action별 role만 검사하며 body `grantId`, `role`, `userId`는 무시한다. 미승인·비활성 계정은 기존 account 상태 오류로 거부한다.
    - 기존 Grant record/action/저장 데이터는 migration 기간 동안 읽기 호환 또는 deprecated action으로 남기되 새 member service 접근에는 참조하지 않는다.
    - **파일 범위:** `backend/access_controller.py`, `backend/handler.py`, `backend/auth_messages.py`, `backend/grant_service.py`의 compatibility 범위, 관련 계약·auth 테스트.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_access_controller.py backend/tests/test_grant_gate.py backend/tests/test_handler_auth.py`
    - _선행 작업: 1.3, 5.4_
    - _요구사항 참조: 10.1~10.7, 11.2~11.3, 12.5_

  - [ ] 6.2 회원·관리자 Grant 신청/승인/GrantSelect UI와 action 제거
    - 회원 마이페이지와 연구·초안 화면에서 token 신청·승인·GrantSelect UI, localStorage와 API action 호출을 제거한다.
    - 관리자 권한 화면에서도 AI token 신청·승인·GrantSelect·Grant revoke UI/action을 제거하되 계정 승인과 admin grants migration compatibility는 보존한다.
    - **파일 범위:** `frontend/src/grants/**`, `frontend/src/App.tsx`, `frontend/src/views/**`, `frontend/src/api.ts`, 관련 frontend types/tests.
    - **테스트/검증 명령:** `cd frontend; npm test -- --run; npm run build`
    - _선행 작업: 6.1_
    - _요구사항 참조: 10.2~10.4, 11.1~11.3_

  - [ ] 6.3 Grant 제거·승인 기반 접근 회귀 테스트 갱신
    - 승인 회원은 grant 없이 research/style/draft/chat/VOC를 사용할 수 있고, 미승인·비활성 회원은 차단되는지 검증한다.
    - body identity field 변조가 권한을 바꾸지 않는지, 기존 Grant 데이터 조회 호환이 새 service authorization에 영향을 주지 않는지 검증한다.
    - **파일 범위:** `backend/tests/test_grant_gate.py`, 신규 `backend/tests/test_account_approval_access.py`, `frontend/src/**/*.test.tsx`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_grant_gate.py backend/tests/test_account_approval_access.py`; `cd frontend; npm test -- --run`
    - _선행 작업: 6.2_
    - _요구사항 참조: 10.1~10.7, 11.2~11.3, 12.5_

- [ ] 7. 관리자 전용 탭/action과 전체 비용 ledger UI/API 구현
  - [ ] 7.1 관리자 action과 전체 비용 집계 API 구현
    - `admin-cost-summary`를 admin role 전용으로 유지하고 월별 전체 합계, provider/model rows, priced total, unpriced usage, 사용자별 aggregate만 반환한다.
    - 과거 Cost_Ledger 형식과 provider별 집계를 읽어 보존하며 prompt, draft body, source excerpt, key를 반환하지 않는다.
    - admin key status/register/rotate/disable과 cost action의 서버 권한 및 key 비노출을 재확인한다.
    - **파일 범위:** `backend/admin_usage.py`, `backend/usage_meter.py`, `backend/handler.py`, `backend/access_controller.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_admin_usage.py backend/tests/test_usage_meter.py backend/tests/test_access_controller.py`
    - _선행 작업: 5.2, 6.1_
    - _요구사항 참조: 8.6~8.8, 9.5~9.6, 11.1, 11.8, 12.5_

  - [ ] 7.2 role별 탭/action visibility와 관리자 비용 UI 구현
    - admin에는 계정 관리·Gemini key·VOC 운영·전체 비용만 표시하고 style/research/draft/chat/VOC 사용자 작성 탭을 숨긴다.
    - member에는 관리자 계정·key·전체 비용 탭과 admin action을 표시하지 않으며 직접 URL/state/action 요청도 서버 403으로 처리한다.
    - 관리자 비용 화면에 월 선택, 사용자별 행, 합계, unpriced, 빈 월, 실패, cache hit 상태를 표시한다.
    - **파일 범위:** `frontend/src/App.tsx`, `frontend/src/views/AdminView.tsx`, `frontend/src/api.ts`, 관련 frontend types/tests.
    - **테스트/검증 명령:** `cd frontend; npm test -- --run; npm run build`
    - _선행 작업: 7.1, 6.2_
    - _요구사항 참조: 9.6, 11.1~11.3, 12.4~12.5_

  - [ ]* 7.3 관리자 비용 집계·권한·비밀값 비노출 속성 테스트 작성
    - 비용 ledger의 사용자 합계와 전체 합계, unpriced 분리, 실패/cache 상태를 검증하고 관리자가 아닌 요청에는 전체 집계가 노출되지 않는지 확인한다.
    - **Property 10: 사용자 scope와 승인 기반 접근은 변조에 강하다.** A/B 사용자와 임의 body identity field에서 데이터 scope와 승인 기반 access가 유지되는지 검증한다.
    - **파일 범위:** `backend/tests/test_admin_usage_properties.py`, `backend/tests/test_user_isolation_property.py` 보강 범위.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_admin_usage_properties.py backend/tests/test_user_isolation_property.py`
    - _선행 작업: 7.1_
    - _요구사항 참조: 2.2~2.3, 9.3, 9.6, 10.1~10.7, 11.2~11.8; 설계 Property 10_

- [ ] 8. 회귀·property·integration·UI 테스트 및 최종 검증
  - [ ] 8.1 backend 통합 회귀 테스트
    - 재료 없음, 단일/다중 run, duplicate source, partial/failed run, source provenance, streaming 지원·미지원·중단, provider quota/fallback/cost ledger를 fake provider/store로 함께 검증한다.
    - A/B 사용자 간 research/source/draft/session/style/usage 격리, Account_Approval 접근, Grant 제거와 deprecated compatibility를 검증한다.
    - VOC, 링크 research safe URL/SSRF·cache·budget, style/research 분리, 기존 Draft history와 과거 Cost_Ledger 보존을 포함한다.
    - **파일 범위:** 신규 또는 보강 `backend/tests/test_ai_draft_integration.py`, `backend/tests/test_user_isolation_property.py`, `backend/tests/test_voc_handler_integration.py`, `backend/tests/test_research_handler_integration.py`.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests/test_ai_draft_integration.py backend/tests/test_user_isolation_property.py backend/tests/test_voc_handler_integration.py backend/tests/test_research_handler_integration.py`
    - _선행 작업: 2.4, 3.3, 4.3, 5.4, 6.3, 7.2_
    - _요구사항 참조: 2.1~2.5, 3.1~3.8, 4.1~4.6, 5.1~5.6, 9.3, 10.1~10.7, 11.4~11.9, 12.1~12.6_

  - [ ]* 8.2 전체 correctness property 회귀 테스트 실행
    - 설계의 Property 1~10 각각에 대응하는 Hypothesis 테스트가 존재하고 최소 100회 실행되는지 확인한다.
    - 상태 단조성, 선택 정규화, prompt/provenance 집합, streaming 등가성, source dedupe, turn 순서, Markdown 중복 억제, provider quota, secret redaction, 사용자 격리를 한 번에 검증한다.
    - **파일 범위:** `backend/tests/test_*_properties.py`, 관련 frontend rendering property fixture.
    - **테스트/검증 명령:** `python -m pytest -q backend/tests -k property`
    - _선행 작업: 2.2, 3.2, 3.4, 4.4, 5.3, 7.3, 8.1_
    - _요구사항 참조: 12.1~12.6; 설계 Correctness Properties 1~10_

  - [ ]* 8.3 UI 회귀 테스트 및 빌드 검증
    - 연구 진행 5단계·partial/budget/failed/connection loss, draft 점진 표시와 fallback, `본문 디벨롭하기`, materialText 제거, source/provenance 초기화, admin/member 탭 visibility를 검증한다.
    - **파일 범위:** `frontend/src/**/*.test.tsx`, `frontend/src/api.ts`, UI 컴포넌트 테스트 fixture.
    - **테스트/검증 명령:** `cd frontend; npm test -- --run; npm run build`
    - _선행 작업: 3.1, 3.3, 4.3, 6.2, 7.2_
    - _요구사항 참조: 1.1~1.6, 3.1~3.6, 4.1~4.6, 5.3~5.6, 6.1~6.9, 11.1~11.3, 12.4_

  - [ ] 8.4 최종 전체 검증 체크포인트
    - backend 전체 테스트, frontend test/build, format과 secret redaction 검증을 실행한다.
    - 기존 VOC·링크 Research_Run·User_Prefix·style/research 분리·Draft history·과거 Cost_Ledger가 보존되고, 재료 없는 초안에 가짜 출처가 없으며 실제 source count만 표시되는지 확인한다.
    - 이 계획 단계에서는 실제 코드·배포·push·IAM·운영 key 변경을 수행하지 않았음을 확인한다.
    - **파일 범위:** 코드 변경 없음. 최종 검증 로그와 테스트 결과만 확인한다.
    - **테스트/검증 명령:** `python -m pytest -q`; `cd frontend; npm test -- --run; npm run build`
    - _선행 작업: 8.1, 8.2, 8.3_
    - _요구사항 참조: 11.4~11.9, 12.1~12.6_

## Notes

- `*`가 붙은 하위 작업은 선택적 테스트 작업이다. 핵심 구현 작업은 별표를 붙이지 않았다.
- 각 하위 작업은 변경 파일 범위와 검증 명령을 포함하며, 실제 구현 시 설계 문서의 API·데이터 모델·오류 매핑을 기준으로 한다.
- 구현 중 계약이나 보존 기준이 바뀌면 먼저 requirements.md/design.md를 갱신하고 이 작업 목록의 선행 작업과 요구사항 참조를 함께 조정한다.
- 운영 provider 호출, 실제 secret, 배포, push, IAM 변경은 이 계획의 범위가 아니다.

## Task Dependency Graph

```json
{
  "waves": [
    {"id": 0, "tasks": ["1.1", "1.3"]},
    {"id": 1, "tasks": ["1.2", "2.1"]},
    {"id": 2, "tasks": ["2.2", "2.3", "3.1"]},
    {"id": 3, "tasks": ["2.4", "3.2", "4.1"]},
    {"id": 4, "tasks": ["3.3", "4.2", "5.1", "6.1"]},
    {"id": 5, "tasks": ["3.4", "4.3", "5.2", "6.2", "7.1"]},
    {"id": 6, "tasks": ["4.4", "5.3", "5.4", "6.3", "7.2"]},
    {"id": 7, "tasks": ["7.3", "8.1"]},
    {"id": 8, "tasks": ["8.2", "8.3"]},
    {"id": 9, "tasks": ["8.4"]}
  ]
}
```
