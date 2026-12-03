# 버그픽스 요구사항 문서

## Introduction

`research-admin-access-gemini`는 키워드만 입력해 글 재료를 수집할 때 발생하는 연구 실행 오류를 수정하고, 무료 Gemini API를 보완 수집 경로와 초안 작성 선택지로 추가하며, `mablop_admin` 관리자 화면과 전체 비용 조회를 정의한다.

첨부 화면에서 확인된 증상은 다음 세 가지가 하나의 키워드 전용 실행에서 연쇄적으로 나타나는 것이다.

- 입력 검증 메시지: `sourceType is invalid`
- 실행 결과 메시지: `summary output could not be parsed`
- 구글 AI 개요 수집 실패

현재 시스템에는 기존 VOC/sourceType 계약, 링크 중심 연구 계약, 키워드 전용 새 계약, SerpApi/Brave 검색 경로, Bedrock 요약 경로가 함께 존재한다. 키워드만 입력한 요청이 기존 계약에 잘못 들어가거나 서로 다른 결과 스키마를 통과하면 입력 거부, 출처 없는 요약, 구글 AI 개요 실패가 구분되지 않는다. 이 문서는 입력 계약을 분리하고 각 단계의 결과·실패·출처·비용을 추적할 수 있게 하는 요구사항을 정의한다.

키워드 전용 연구의 정상 조건은 유효한 키워드가 있고 직접 링크가 없거나 비어 있으며, 요청이 키워드 연구 계약으로 판별되고, 선택된 검색 제공자가 반환한 출처가 표준 Info_Source 계약으로 정규화되는 경우이다. 기존 VOC 요청의 `sourceType` 값은 키워드 연구 입력의 필수 필드가 아니며, 키워드 연구가 VOC 레코드 계약으로 해석되어서는 안 된다.

이번 문서는 요구사항만 정의한다. 실제 코드 수정, 배포, push, IAM 변경 및 배포 후 비밀키 권한 변경은 포함하지 않으며 별도 승인 단계로 남긴다.

## Bug Analysis

### Current Behavior (Defect)

키워드 연구의 버그 조건은 다음과 같이 정의한다.

```pascal
FUNCTION isBugCondition(X)
  INPUT: X of type ResearchRequest
  OUTPUT: boolean

  RETURN X.keyword is a non-empty string
     AND X.links is missing or an empty array
     AND (
       X is validated as a VOC/sourceType payload
       OR X is sent through a legacy link/sourceType schema
       OR the selected provider result is not normalized to Info_Source
       OR the summary parser receives a schema different from the requested research mode
       OR the Google AI overview provider fails without a provider-specific result
     )
END FUNCTION
```

1.1 WHEN `keyword`만 입력하고 `links`를 생략하거나 빈 배열로 보낸다 THEN 시스템은 키워드 연구 요청으로 확정하지 못하고 기존 VOC/sourceType 계약의 검증을 적용해 `sourceType is invalid`을 반환하거나, 어느 계약이 선택되었는지 응답에 남기지 않는다.

1.2 WHEN 키워드 연구 요청에 VOC/sourceType 전용 값 또는 레거시 링크 전용 필드를 함께 보내지 않는다 THEN 시스템은 키워드 연구에 필요하지 않은 `sourceType`을 필수 또는 허용 열거값으로 검사해 정상적인 키워드 요청을 거부할 수 있다.

1.3 WHEN 키워드 검색 결과 또는 구글 AI 개요 결과가 반환된다 THEN 시스템은 결과를 공통 `Info_Source` 계약으로 정규화하지 못하거나 서로 다른 `sourceType` 값을 혼용해 요약 입력의 유효한 출처 식별자가 일치하지 않을 수 있다.

1.4 WHEN 수집된 출처가 일부 실패했거나 구글 AI 개요가 실패한다 THEN 시스템은 실패한 제공자, 단계, 검색어, 출처 식별자, 재시도 가능 여부를 분리해 기록하지 않고 단순히 구글 AI 개요 수집 실패로 표시할 수 있다.

1.5 WHEN 키워드 연구 자료를 요약 모델에 전달한다 THEN 시스템은 키워드 재료 스키마와 기존 summary 스키마 중 하나를 명확히 선택하지 않아 모델 출력이 요청된 파서의 JSON 구조와 달라질 수 있다.

1.6 WHEN 요약 모델이 JSON 외 텍스트, 잘못된 JSON, 또는 출처 식별자가 없는 결과를 반환한다 THEN 시스템은 `summary output could not be parsed`를 반환하면서도 수집된 원본 출처와 부분 결과를 보존하지 못하거나 파싱 실패 원인을 구분하지 못한다.

1.7 WHEN SerpApi 키가 없거나 SerpApi가 호출 한도를 초과하거나 응답에 AI 개요가 없다 THEN 시스템은 Brave 검색, Gemini 웹 자료 수집 또는 명확한 부분 결과로 전환하지 못하고 구글 AI 개요 실패를 전체 키워드 연구 실패처럼 보이게 할 수 있다.

1.8 WHEN 사용자가 기존 링크 기반 연구를 실행한다 THEN 키워드 전용 계약을 기존 Primary_Link_Set 계약과 분리하지 않아 0개 링크 키워드 요청과 3~5개 링크 요청이 같은 cardinality 또는 sourceType 검증을 통과한다.

1.9 WHEN 관리자가 아닌 사용자가 Gemini API key를 등록하거나 관리자용 비용·키 화면의 API를 직접 호출한다 THEN 현재 요구되는 화면 숨김만으로는 서버 권한 검증이 보장되지 않아 관리자 데이터 또는 비밀값 접근 위험이 생긴다.

1.10 WHEN `mablop_admin`으로 로그인한 사용자가 일반 사용자 탭의 직접 URL 또는 action을 요청한다 THEN 클라이언트에서 탭을 숨기는 것만으로는 스타일 학습, 글 재료 수집, 초안 작성 실행을 차단하지 못할 수 있다.

1.11 WHEN 월별 비용을 조회한다 THEN 사용자별 모델, 호출, 입출력 토큰, 예상 비용을 합산하는 공통 원장이 없거나 가격이 등록되지 않은 모델을 0원으로 처리해 총액을 과소계상할 수 있다.

1.12 WHEN 한 사용자가 다른 사용자의 연구 결과, Gemini key 메타데이터, 초안, 비용 기록을 요청한다 THEN 요청 본문의 userId나 화면 필터를 신뢰하면 사용자별 S3·응답 격리가 깨질 수 있다.

### Expected Behavior (Correct)

다음 고정 함수와 속성을 적용한다.

```pascal
FUNCTION isBugCondition(X)
  INPUT: X of type ResearchRequest
  OUTPUT: boolean

  RETURN X.keyword is a non-empty string
     AND X.links is missing or an empty array
     AND X is evaluated by any legacy VOC/sourceType or link-only contract
END FUNCTION

// Property: Fix Checking
FOR ALL X WHERE isBugCondition(X) DO
  result <- runKeywordResearch'(X)
  ASSERT result does not return sourceType validation error
     AND result identifies keyword contract and provider stage
     AND every returned source has a valid sourceId, sourceType, URL-or-provider-reference,
         status, collectedAt, and source label
     AND summary parsing failure never erases collected sources or hides its cause
END FOR

// Property: Preservation Checking
FOR ALL X WHERE NOT isBugCondition(X) DO
  ASSERT F(X) = F'(X)
END FOR
```

2.1 WHEN `keyword`가 1~80자의 비어 있지 않은 문자열이고 `links`가 생략되거나 빈 배열이다 THEN 시스템은 요청을 `keyword-research` 계약으로 판정하고 `sourceType`을 VOC 입력의 필수값으로 요구하지 않으며, 검증 결과에 계약 유형을 기록해야 한다.

2.2 WHEN `links`가 제공된 링크 기반 요청이다 THEN 시스템은 기존 Primary_Link_Set 규칙, 안전한 URL 검증, 사용자별 연구 저장, 출처 표시, Bedrock Grant 검사를 계속 적용하고 키워드 전용 계약의 0개 링크 규칙을 적용하지 않아야 한다.

2.3 WHEN `sourceType`이 VOC 레코드에 사용된다 THEN 시스템은 기존 허용값을 그대로 검증하고, 키워드 연구 요청의 `sourceType`을 VOC/sourceType 값으로 변환하거나 VOC 저장소에 저장하지 않아야 한다.

2.4 WHEN 키워드 연구 요청이 검증되면 THEN 실행 결과는 요청 계약, 키워드, 선택된 provider, provider별 실행 상태, 검색어, 호출 수, 비용 제어 결과를 추적 가능한 메타데이터로 반환해야 한다.

2.5 WHEN 검색 제공자 또는 Gemini가 반환한 결과를 저장한다 THEN 시스템은 모든 결과를 공통 `Info_Source`로 정규화하고 `sourceId`, `sourceType`, `title`, `url` 또는 provider reference, `query`, `collectedAt`, `status`, `excerpt`, `errorCode`, `errorMessage`, `sourceLabel`을 일관된 필드로 보존해야 한다.

2.6 WHEN 키워드 연구 결과를 요약한다 THEN 시스템은 키워드 재료 출력 스키마를 명시적으로 선택하고, `overview`, `sections`, `points`, `titleIdeas`, `keywords`, `facts`, `generatedInterpretation`, `unverified`를 파싱하며, 각 사실·point가 실제 `sourceId`를 가리키는지 확인해야 한다.

2.7 WHEN 요약 모델 호출이 실패하거나 JSON 파싱에 실패하거나 출처 식별자가 유효하지 않다 THEN 시스템은 실행을 예외로 중단하지 않고 수집된 출처, 실패 단계, 실패 원인, 재시도 가능 여부, 부분 결과를 반환하며 검증되지 않은 내용을 사실로 표시하지 않아야 한다.

2.8 WHEN Gemini 무료 API를 사용해 키워드 관련 웹 자료를 수집한다 THEN 시스템은 무료 사용 범위에서 허용된 모델·웹 검색 또는 grounding 경로만 사용하고, 응답에 포함된 출처 URL·제목·검색어·수집 시각을 `Info_Source`로 표시해야 한다. Gemini가 직접 출처를 제공하지 못하면 해당 내용을 사실 출처로 표시하지 않고 미검증 또는 생성 결과로 표시해야 한다.

2.9 WHEN Gemini API key가 없거나 호출 실패, 인증 실패, 일시적 네트워크 오류, 응답 구조 오류, JSON 파싱 실패 또는 무료 쿼터 초과가 발생한다 THEN 시스템은 실패 유형을 각각 식별하고, 이미 성공한 SerpApi/Brave/Gemini 출처와 부분 결과를 보존하며, 재시도 가능한 오류와 사용량 한도 도달을 구분해야 한다.

2.10 WHEN Gemini 웹 수집이 활성화되어 있다 THEN 시스템은 동일한 키워드와 동일한 정규화 설정에 대해 중복 호출을 줄이는 캐시와 실행별 `maxRequests`, `maxSearchCalls`, 입력 문자, 출력 토큰, 예상 비용 상한을 적용하고, 상한에 도달하면 추가 호출을 하지 않고 부분 결과와 비용 제어 상태를 반환해야 한다.

2.11 WHEN SerpApi 또는 Brave가 기존 연구 경로로 설정되어 있다 THEN 시스템은 기존 제공자의 사용자 설정·계약·출처 표시를 제거하거나 자동 중복 호출하지 않아야 한다. Gemini는 키워드 웹 자료와 구글 AI 개요를 보완하는 별도 provider로 식별되어야 하며, provider 선택 순서와 fallback은 실행 결과에 기록되어야 한다.

2.12 WHEN 기본 provider가 실패하고 fallback이 허용된 실행이다 THEN 시스템은 동일한 검색을 무제한 반복하지 않고 설정된 순서의 다음 provider를 비용 상한 안에서 한 번만 시도해야 한다. fallback이 비활성화되었거나 모든 provider가 실패하면 실패 원인과 재시도 방법을 표시하되 이미 수집된 결과를 성공 결과처럼 가장하지 않아야 한다.

2.13 WHEN 관리자가 유효한 Gemini API key를 등록 또는 교체한다 THEN 시스템은 관리자 역할을 서버에서 확인하고 key 자체를 응답, 로그, 브라우저 저장소, 일반 사용자 데이터 또는 출처 본문에 노출하지 않으며, 키의 존재·상태·마지막 사용 시각 같은 비밀이 아닌 메타데이터만 반환해야 한다.

2.14 WHEN 일반 사용자가 Gemini 초안 작성 방식을 선택한다 THEN 시스템은 관리자 key를 직접 전달받지 않고, 관리자 정책으로 허용된 Gemini 호출만 서버를 통해 수행하며 사용자 요청·연구 자료·초안은 해당 사용자의 User_Prefix에만 저장해야 한다.

2.15 WHEN 사용자가 초안 작성 provider를 선택하지 않는다 THEN 시스템은 기존 Bedrock Grant 방식의 기존 우선순위를 유지해야 한다. 사용자가 Gemini 방식을 선택하면 유효한 Gemini 사용 정책과 서버 보관 key를 사용하고, Gemini가 불가하면 명시적으로 허용된 경우에만 Bedrock Grant 방식으로 fallback하며 무단으로 다른 사용자 key나 Grant를 사용하지 않아야 한다.

2.16 WHEN Bedrock Grant 방식으로 초안을 작성한다 THEN 기존 Grant의 승인·만료·사용자 소유 검사를 먼저 적용하고, Gemini key를 등록했다는 이유만으로 Bedrock Grant 검사를 우회하지 않아야 한다. WHEN Gemini 방식으로 초안을 작성한다 THEN Bedrock Grant가 없다는 이유만으로 실패시키지 않되 Gemini 정책과 비용 상한을 적용해야 한다.

2.17 WHEN `mablop_admin`으로 로그인한 사용자가 관리자 페이지를 연다 THEN Frontend는 스타일 학습, 글 재료 수집, 초안 작성, 일반 사용자 전용 결과 작업 탭을 숨기고, 관리자 계정 관리, Gemini key 관리, 운영자 문의 게시판, 전체 비용 화면 및 필요한 관리자 상태 화면만 표시해야 한다.

2.18 WHEN `mablop_admin`이 일반 사용자 작업 action을 호출하거나 일반 사용자가 관리자 action·Gemini key action·전체 비용 action을 호출한다 THEN Backend는 현재 Session_Token의 userId와 role을 서버에서 확인해 권한 오류를 반환하고, 요청 본문의 role, loginId, userId, 탭 상태를 권한 근거로 사용하지 않아야 한다.

2.19 WHEN 관리자가 월과 사용자별 비용 화면을 조회한다 THEN 시스템은 선택한 월의 각 사용자에 대해 모델별 호출 수, 입력 토큰, 출력 토큰, 예상 비용, 비용 계산 통화와 산정 상태를 표시하고, 모든 사용자 합계와 전체 합계를 함께 제공해야 한다.

2.20 WHEN 사용량 원장에 가격표가 없는 모델 또는 provider가 포함된다 THEN 시스템은 해당 항목을 `가격 미등록`으로 표시하고 비용을 확정된 0원으로 대체하지 않으며, 미산정 금액과 등록 필요 상태를 사용자별 합계 및 전체 합계에서 명확히 구분해야 한다.

2.21 WHEN 비용 기록을 생성하거나 조회한다 THEN 시스템은 인증된 acting user의 연구·요약·초안 호출만 해당 사용자에게 귀속하고, 관리자 전체 화면만 서버 권한으로 모든 사용자 집계를 조회하며, 한 사용자의 원문·프롬프트·API key·초안 내용은 비용 목록에 불필요하게 포함하지 않아야 한다.

2.22 WHEN 키워드 연구, Gemini 수집, Bedrock 또는 Gemini 초안, 비용 집계가 완료된다 THEN 시스템은 사용한 모델·provider, 호출 수, 입력·출력 토큰, 예상 비용, 캐시 여부, 실패·쿼터 상태를 비용 원장과 실행 결과에 일관되게 연결해야 한다.

### Unchanged Behavior (Regression Prevention)

3.1 WHEN 기존 사용자가 정상적인 Session_Token으로 로그인하고 자신의 작업을 수행한다 THEN 시스템은 기존 로그인, 계정 상태 확인, Session_Token 만료·자격 변경 검증, 관리자 승인 모델을 계속 적용해야 한다.

3.2 WHEN 일반 사용자가 연구 결과, 초안, VOC, 스타일 학습 자료 또는 활동 기록을 조회한다 THEN 시스템은 검증된 Session_Token의 userId로만 S3 User_Prefix를 결정하고 다른 사용자의 데이터·캐시·출처·비용 원장을 반환하지 않아야 한다.

3.3 WHEN 기존 링크 기반 Research_Run을 실행한다 THEN 시스템은 안전한 URL 정규화와 SSRF 방어, 0~5개 링크 검증의 기존 동작, 링크별 실패 보존, 연구 출처 표시, 캐시 및 Cost_Budget을 유지해야 한다. 키워드 전용 요청을 위해 링크 기반 규칙을 완화하거나 우회하지 않아야 한다.

3.4 WHEN 기존 SerpApi 또는 Brave 검색을 사용하는 설정이다 THEN 시스템은 해당 provider의 기존 결과를 삭제·변조하지 않고, 검색어·결과 URL·제목·수집 시각·실패 상태를 기존 연구 출처로 표시해야 한다. Gemini 추가는 기존 provider를 자동으로 중복 호출하거나 기존 비용 상한을 초과시키지 않아야 한다.

3.5 WHEN 기존 Bedrock Grant가 승인되고 만료되지 않았다 THEN 사용자는 기존 Grant 방식으로 스타일 학습, 이미지 분석, 초안 작성 등 허용된 작업을 수행할 수 있어야 하며, Gemini key 기능 추가가 Grant 상태를 변경하거나 Grant가 없는 사용자에게 Bedrock을 허용하지 않아야 한다.

3.6 WHEN 연구·초안·스타일 학습 자료를 저장한다 THEN 시스템은 기존 S3 비공개 저장, 서버 측 암호화, 사용자별 prefix, 브라우저의 직접 Bedrock 호출 금지, 연구 출처 표시 원칙을 유지해야 한다.

3.7 WHEN 요약·초안 결과에 출처가 있는 사실과 모델 생성 내용이 함께 표시된다 THEN 시스템은 출처가 확인된 내용은 연결된 제목·도메인·링크와 함께 사실로 표시하고, 모델의 요약·해석·제안·출처 미확인 내용은 생성 또는 미검증으로 구분해야 한다.

3.8 WHEN 원본 수집 링크 하나, 검색 provider 하나, Gemini provider 하나 또는 요약 호출 하나가 실패한다 THEN 시스템은 다른 성공한 출처와 이미 저장된 부분 결과를 폐기하지 않고 실패 상태와 원인을 표시해야 한다.

3.9 WHEN 일반 사용자가 VOC를 등록·조회·수정하거나 관리자가 운영자 문의 게시판을 관리한다 THEN 기존 VOC/sourceType 계약, 사용자별 VOC 격리, 관리자 상태 변경·답변 권한을 유지해야 하며 키워드 연구의 sourceType 분리가 VOC 기능을 깨뜨리지 않아야 한다.

3.10 WHEN 사용자가 S3에 저장된 자신의 스타일 학습 자료와 기존 초안을 사용한다 THEN 시스템은 기존 레거시 데이터 연결, 스타일 프로필·벡터 인덱스·초안 이력, 이미지 경로 권한 검사를 변경하지 않아야 한다.

3.11 WHEN 관리자가 아닌 계정이 관리자 탭을 보지 못한다 THEN 이는 Frontend 표시 제어에 그치지 않고 Backend의 action 권한 검증과 일치해야 하며, 정상적인 일반 사용자 화면·로그인·사용자별 연구·초안 흐름은 계속 사용할 수 있어야 한다.

3.12 WHEN 비용 데이터가 없는 월, 사용량이 없는 사용자, 실패한 호출 또는 캐시 적중 호출을 조회한다 THEN 시스템은 빈 상태·0회·실패·캐시 적중을 서로 구분해 표시하고, 실제 호출이 없다는 이유로 다른 사용자의 데이터나 임의의 비용을 포함하지 않아야 한다.

3.13 WHEN 관리자 화면에서 Gemini key를 등록·교체·비활성화한다 THEN 기존 계정 로그인, Session_Token, Bedrock Grant, VOC 게시판, S3 사용자 격리에는 영향을 주지 않아야 한다. 키 삭제·권한 변경·IAM 변경·배포는 이 문서의 자동 동작으로 수행하지 않고 별도 승인 후에만 다뤄야 한다.

3.14 WHEN 시스템이 Gemini 무료 API의 호출 실패, JSON 파싱 실패, 쿼터 초과 또는 가격 미등록을 처리한다 THEN 시스템은 비밀값을 오류 메시지와 로그에 포함하지 않고, 기존 내부 오류의 일반 메시지·인증 오류·권한 오류·출처 미확인 표시 원칙을 유지해야 한다.
