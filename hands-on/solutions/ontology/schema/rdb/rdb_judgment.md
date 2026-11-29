# RDB 판정표 (Phase 3)

관계형 데이터베이스(RDB)의 표 8개를 살펴, 어떤 표가 업무 대상의 유형(클래스)이고 어떤 표가 대상 사이의
이음(관계)인지 가린 기록임. 판정 순서와 규칙은 `prompts/design-kg-schema-ontology.md`의 Step 3.1에서
Step 3.4까지를 그대로 따름.

용어 한 줄 풀이

- 클래스: 회원이나 카드처럼 한 건 한 건을 가려낼 수 있는 업무 대상의 유형
- 관계: 두 대상을 잇기만 하는 자리. 그 자체로 한 건을 가려내지는 않음
- 업무 열: 그 한 건의 내용을 설명하는 칸. 한 건을 구별하는 키(PK)나 다른 기록을 가리키는 키(FK)는 빼고 셈
- PK(기본 키): 표에서 한 줄을 가려내는 칸
- FK(외래 키): 다른 표의 한 줄을 가리키는 칸
- 업무 뷰: 앱 조회 계정에만 열어 준 가상의 표. 원본 표는 앱이 직접 읽지 못함
- 세션 조건: 조회할 때마다 붙여 주는 값. 여기서는 회원 키, 기준일, 거래 제공 시작일 세 가지

이번 실행에서 쓴 조회 조건은 회원 M-1042, 기준일 2026-08-31, 거래 제공 시작일 2025-08-01임.
설계용 평가셋(`eval-set-design.json`)의 `sample_scope`와 같은 값임.

## 0. 확인이 필요한 가정

승인 전에 사용자가 보아야 할 항목임. 프롬프트의 승인 규칙에 따라 추천값으로 진행하고 여기에 모음.

| 번호 | 가정 | 근거 | 바뀌면 다시 할 Step |
|---|---|---|---|
| B1 | `product_annual_fee`를 클래스로 두지 않고 카드의 연회비 속성으로 둠 | 허용 뷰가 합계 연회비 한 칸만 주고 기본 연회비와 서비스 연회비를 주지 않음 | Step 3.4, Step 3.5 |
| B2 | `delinquency`를 회원의 달별 연체 현황 클래스로 둠 | PK가 회원 키와 기준월 두 칸이라 한 줄이 회원과 달의 조합 한 건임 | Step 3.4, Step 3.5 |
| B3 | `card_txn`의 개별 거래는 설계 범위 밖으로 둠 | 허용 뷰 어디에도 거래 번호가 없고 역량 질문이 달별과 업종별 합계까지만 물음 | Step 3.4, Step 2.8 |
| B4 | `lab_metadata`를 제외 후보로 둠 | 실습 환경 기준값 표이며 어느 역량 질문도 쓰지 않음 | Step 3.4 |
| B5 | 추정 FK 후보 2건을 모두 FK로 세지 않음 | 둘 다 가리키는 방향이 거꾸로인 거짓 후보임. 아래 2절에서 표본 조회로 확인함 | Step 3.2 |
| B6 | `card_ref`를 카드의 조회용 키로 쓰되 영구 식별자로 쓰지 않음 | 뷰 정의에서 조회할 때마다 매기는 일련번호임. 아래 4절에서 설명함 | Step 3.5, Step 6.3 |
| B7 | 월을 나타내는 `character(7)`과 `text`를 `xsd:gYearMonth`에 대응시킴 | 값이 모두 `2026-08`처럼 네 자리 연도와 두 자리 월임 | Step 3.5 |
| B8 | 큰 정수(`bigint`)를 `xsd:integer`에 대응시킴 | 금액 합계이며 소수가 없음. 자릿수 상한을 따로 두지 않음 | Step 3.5 |

## 1. 조사 대상과 숫자

`structure.json`에서 읽은 값임.

| 항목 | 수 |
|---|---:|
| 일반 테이블 | 8 |
| 열 | 36 |
| PK | 8 |
| UNIQUE 제약 | 0 |
| FK 제약 | 6 (그 가운데 열 두 칸짜리 복합 FK 1개) |
| 자기 자신을 가리키는 FK | 0 |
| 뷰 | 11 (업무 뷰 7개, 내부 뷰 4개) |
| 앱 조회 계정이 읽을 수 있는 것 | 뷰 9개와 표 1개 (아래 4절) |

## 2. 판정 전 확인 다섯 가지 (Step 3.2 머리말)

| 확인 항목 | 이번 DB에서의 결과 |
|---|---|
| FK 개수는 제약 수로 셈 | `card`의 상품 키와 브랜드 두 칸짜리 FK를 1개로 셈. 전체 FK 제약 6개 |
| 자기 자신을 가리키는 FK | 0개. 해당 없음 |
| PK가 곧 FK인 1:1 확장 테이블 | 없음. 다만 아래 「규칙이 다루지 않은 모양」 참고 |
| 추정 FK 후보 | 글자 그대로 적용하면 2건이 나오나 둘 다 거짓 후보라 0개로 셈 |
| 뷰만 허용된 경우 | 아님. 구조 조사 계정으로 원본 표를 모두 읽었음(`view_only_mode: false`) |

### 추정 FK 후보 판정

프롬프트의 규칙은 "FK 제약에 속하지 않으면서 다른 테이블의 PK 열과 이름과 자료형이 같은 열"임.
이 문장을 그대로 적용해 열 36개를 훑은 결과 2건이 걸렸음.

| 후보 | 왜 걸렸나 | 표본 조회 결과 | 판정 |
|---|---|---|---|
| `member.member_id` | `delinquency`의 PK가 회원 키와 기준월 두 칸이라, 회원 키가 '다른 표의 PK 열'로 보임 | `delinquency`에 한 줄도 없는 회원이 6명 있음 | FK 아님. 방향이 거꾸로이며 값도 다 들어 있지 않음 |
| `product.product_id` | `product_annual_fee`의 PK가 상품 키와 브랜드 두 칸이라, 상품 키가 '다른 표의 PK 열'로 보임 | `product_annual_fee`에 없는 상품은 0개 | FK 아님. 이미 반대 방향(`product_annual_fee` → `product`)의 FK 제약이 있음 |

두 건 모두 자기 표의 PK 열이며, 걸린 상대 쪽 PK는 그 표가 이미 이쪽을 가리키고 있는 복합 PK임.
따라서 추정 FK는 0개로 세고 판정표를 그대로 적용함. 이 판단은 가정 B5로 승인 대상에 올림.

### 규칙이 다루지 않은 모양

PK의 일부만 FK인 표가 둘 있음. 프롬프트는 'PK가 곧 FK인 1:1 확장 테이블'만 다루고 이 모양은 다루지 않음.

| 표 | PK | PK 가운데 FK인 칸 | 한 줄이 뜻하는 것 |
|---|---|---|---|
| `delinquency` | 회원 키 + 기준월 | 회원 키 | 한 회원의 한 달 연체 현황 |
| `product_annual_fee` | 상품 키 + 브랜드 | 상품 키 | 한 카드상품의 한 브랜드 연회비 |

둘 다 1:1이 아니라 1:여럿 확장이므로 사용자 확인으로 넘기지 않고 판정표를 적용했으며,
결과를 가정 B1과 B2로 승인 대상에 올림.

## 3. 테이블 1차 판정 (Step 3.2)

표를 위에서부터 적용해 처음 걸린 줄로 판정함. 판정표의 줄 번호는 아래와 같음.

1. 다른 테이블의 FK가 가리키는 테이블 → 클래스
2. 나가는 FK가 0개 또는 1개 → 클래스
3. 나가는 FK가 3개 이상 → 여러 대상을 잇는 클래스
4. FK가 2개이고 업무 열이 없음 → 관계
5. FK가 2개이고 업무 열이 있음 → 클래스 또는 속성이 있는 관계

| 테이블 | 행 수 | PK | 나가는 FK | 들어오는 FK | 업무 열 | 걸린 줄 | 1차 후보 |
|---|---:|---|---:|---|---:|---:|---|
| `public.card` | 1,200 | card_id | 2 | `card_txn.card_id` | 2 (issue_date, status) | 1 | 클래스 |
| `public.card_txn` | 78,802 | txn_id | 2 | 없음 | 3 (txn_date, amount, approval_code) | 5 | 클래스 또는 속성이 있는 관계 |
| `public.delinquency` | 6,780 | member_id + base_month | 1 | 없음 | 3 (overdue_days, overdue_count_12m, overdue_amount) | 2 | 클래스 |
| `public.lab_metadata` | 7 | key | 0 | 없음 | 1 (value) | 2 | 클래스 |
| `public.member` | 600 | member_id | 0 | `card.member_id`, `delinquency.member_id` | 3 (segment_id, join_date, age_band) | 1 | 클래스 |
| `public.merchant` | 80 | merchant_id | 0 | `card_txn.merchant_id` | 2 (merchant_name, category) | 1 | 클래스 |
| `public.product` | 64 | product_id | 0 | `product_annual_fee.product_id` | 4 (product_name, effective_date, family_card_available, family_card_rule) | 1 | 클래스 |
| `public.product_annual_fee` | 133 | product_id + brand | 1 | `card.product_id,brand` | 3 (base_fee, service_fee, total_fee) | 1 | 클래스 |

판정표가 업무 뜻과 어긋난 자리

| 테이블 | 판정표의 답 | 업무 뜻 | 어긋난 까닭 |
|---|---|---|---|
| `card_txn` | 클래스 또는 속성이 있는 관계(갈림) | 거래 한 건은 분명한 클래스 | 프롬프트는 셋째 줄에서 거래를 'FK 3개 이상'의 보기로 들었으나 이 거래 표는 FK가 2개라 다섯째 줄로 떨어짐 |
| `lab_metadata` | 클래스 | 업무 대상이 아닌 실습 환경 설정 값 | 판정표에 '업무 대상이 아님' 줄이 없어 1차에서는 가릴 수 없고 Step 3.4에서야 제외됨 |
| `product_annual_fee` | 클래스 | 카드상품의 브랜드별 연회비 값 | 첫째 줄과 둘째 줄 모두 클래스라 순서와 무관하게 같은 답이 나옴. 속성으로 접을지는 판정표가 말해 주지 않음 |

## 4. 앱이 실제로 읽을 수 있는 것

판정 결과를 쓰려면 앱 조회 계정이 그 값을 읽을 수 있어야 함. 이번 실행에서 권한을 직접 확인함
(`rdb/access_check.json`).

| 읽을 수 있는 것 | 수 | 목록 |
|---|---:|---|
| 업무 뷰(`app`) | 7 | customer_cards, customer_daily_usage, customer_delinquency, customer_delinquency_history, customer_profile, merchant_usage, monthly_usage |
| 내부 뷰(`app_internal`) | 2 | customer_cards_full, member_basic |
| 원본 표 | 1 | public.lab_metadata (기준일 등 실습 기준값) |
| 읽을 수 없는 내부 뷰 | 2 | request_scope, usage_months (권한 없음) |

회원 격리는 원본 표 네 개(`member`, `card`, `card_txn`, `delinquency`)에 걸린 행 수준 보안 규칙이 맡음.
규칙 조건은 모두 `member_id = current_setting('app.member_id')` 꼴임. 그래서 업무 뷰에는 회원 키 열이
아예 없고, 회원은 세션 조건으로만 지정함. 회원 키를 결과 열로 돌려주는 것은 `app_internal.member_basic`
하나뿐임.

`card_ref`에 관한 주의

`app_internal.customer_cards_full`의 정의는 `'CARD_' || lpad(row_number() OVER (ORDER BY card_id), 3, '0')`임.
곧 조회할 때마다 그 회원의 카드를 카드 키 순서로 줄 세워 번호를 새로 매기는 값임.
같은 회원과 같은 기준일이면 늘 같은 값이 나오지만, 회원이 다르면 `CARD_001`이 서로 다른 카드를 가리킴.
한 회원 안에서 뷰끼리 이을 때만 쓰고, 두고두고 쓰는 식별자로는 쓰지 않음(가정 B6).
두고두고 쓸 카드 키가 필요하면 `app_internal.customer_cards_full.card_id`를 씀.

## 5. 역량 질문과 업무 뷰 대조 (Step 3.3)

DB 값을 읽는 역량 질문은 6개임(`DB 조회` 4개와 `DB와 문서의 조합` 2개).
아래 결과는 이번 실행에서 실제로 조회해 얻은 값임(`rdb/probe_step3.json`).

| 역량 질문 | 답에 필요한 값 | 상세 수준 | 근거 뷰 | 조회 가능 | 이번 실행 결과 |
|---|---|---|---|---|---|
| CQ-12 보유 카드와 연회비 | 카드 이름, 브랜드, 발급일, 상태, 연회비 | 카드 한 장 | `app.customer_cards` | 가능 | 2행. 한빛 단골생활(국내전용, 17,000원), 한빛 살림시간(해외 B, 17,000원), 둘 다 ACTIVE |
| CQ-13 달별 사용액 | 달과 승인 금액 | 카드와 달의 조합 한 칸 | `app.monthly_usage` | 가능하나 여섯 달까지만 | 12행(카드 2 곱하기 달 6). 달별 합계 1,180,000원에서 1,574,000원 |
| CQ-14 최근 끝난 달 연체 | 기준월, 연체 금액, 연체 일수, 열두 달 연체 월 수 | 회원과 달의 조합 한 칸 | `app.customer_delinquency` | 가능 | 1행. 2026-08, 0원, 0일, 0개월 |
| CQ-15 많이 쓴 업종 | 업종 이름과 승인 금액 | 카드, 달, 가맹점의 조합 한 칸 | `app.merchant_usage` | 가능하나 업종으로 다시 모아야 함 | 업종 8개. 교육 1,541,087원(19건)이 가장 많음 |
| CQ-16 보유 카드의 실적 조건 | DB 쪽은 보유 카드의 상품 키 | 카드 한 장 | `app.customer_cards.product_id` | DB 쪽 가능 | D2-C012, D2-C059. 문서 쪽 조건은 Phase 4 이후에 다룸 |
| CQ-18 상담에서 말한 금액 대조 | 2026-03의 승인 금액과 건수 | 회원과 달의 조합 한 칸 | `app.monthly_usage` | 가능 | 1,574,000원 16건. 상담 기록에 적힌 값과 같음 |

문서도 함께 쓰는 역량 질문의 연결 키

| 역량 질문 | DB에서 읽을 값 | 문서에 이을 키 | 연결 지점 |
|---|---|---|---|
| CQ-16 | 보유 카드의 상품 키 | 혜택 안내 조각의 `card_id` 메타데이터 | CP-01 (값 같음) |
| CQ-18 | 2026-03 승인 금액과 건수 | 상담 조각의 회원 표시 `member_pseudo_id` | CP-03 (회원 키를 해시로 바꿈) |

DB로는 답할 수 없는 것

| 항목 | 원본 표에는 | 허용 뷰에는 | 결론 |
|---|---|---|---|
| 고객군 | `member.segment_id`에 1에서 6까지 값이 있고 뜻도 적혀 있음(신규 가입, 장기 보유, VIP, 휴면 직전, 다중 카드, 연회비 부담). 각 100명 | 어느 뷰에도 없음 | CQ-19를 DB로 답할 수 없음. Phase 2가 고른 '문서 검색' 경로가 맞음을 조회로 확인함 |
| 개별 거래 한 건 | `card_txn.txn_id` 등 | 어느 뷰에도 없음. 달별, 업종별, 일별 합계만 나옴 | 개별 거래는 설계 범위 밖(가정 B3). Phase 2의 범위 밖 목록과 같음 |
| 일곱 달 이전의 달별 사용액 | `card_txn`에 있음 | `monthly_usage`가 기준월에서 다섯 달 전까지만 만듦 | 여섯 달을 넘는 질문은 조회 불가. 지금 역량 질문은 여섯 달만 물음 |
| 기본 연회비와 서비스 연회비 | `product_annual_fee.base_fee`, `service_fee` | 합계 연회비 한 칸만 나옴 | 나눠 묻는 역량 질문이 없어 문제 없음 |
| 가족카드 발급 가능 여부와 규정 | `product.family_card_available`, `family_card_rule` | 어느 뷰에도 없음 | 쓰는 역량 질문이 없어 문제 없음 |

'조회 불가'로 판정된 역량 질문은 없음. CQ-19는 Phase 2에서 이미 문서 경로로 두었으므로
Step 2.8의 경로를 고칠 일이 없고 Phase 2 승인을 다시 받을 필요도 없음.

## 6. 클래스와 관계 후보 최종 판정 (Step 3.4)

### ① 클래스와 관계 후보의 적합성

| 테이블 | 1차 후보 | 최종 판정 | 유지하거나 바꾼 까닭 | 관련 역량 질문 |
|---|---|---|---|---|
| `member` | 클래스 | 클래스 `card:Member` 회원 | 유지. 역량 질문 여섯 개가 모두 이 회원 한 명을 가리켜 답을 좁힘 | CQ-12 ~ CQ-16, CQ-18 |
| `card` | 클래스 | 클래스 `card:Card` 카드 | 유지. 보유 카드 한 장이 답의 단위임 | CQ-12, CQ-13, CQ-15, CQ-16 |
| `product` | 클래스 | 클래스 `card:CardProduct` 카드상품 | 유지. 문서의 혜택 안내와 잇는 자리가 상품 키라 반드시 클래스로 있어야 함 | CQ-05, CQ-12, CQ-16, CQ-17 |
| `product_annual_fee` | 클래스 | 속성으로 바꿈. `card:Card`의 `card:annualFee` | 변경. 허용 뷰가 합계 한 칸만 주고, 카드 한 장이 상품과 브랜드를 모두 정하므로 조합이 카드로 결정됨 | CQ-12 |
| `merchant` | 클래스 | 클래스 `card:Merchant` 가맹점. 업종은 코드값 | 유지하되 업종은 클래스로 만들지 않고 분류 코드로 둠(Step 6.1 표에 따라 `skos:Concept`) | CQ-11, CQ-15 |
| `delinquency` | 클래스 | 클래스 `card:DelinquencyStatus` 달별 연체 현황 | 유지. 한 줄이 회원과 달의 조합 한 건이라 개별 건으로 가려짐 | CQ-14 |
| `card_txn` | 갈림 | 클래스 `card:Transaction`이 맞으나 설계 범위 밖. 대신 집계 클래스 둘을 둠 | 변경. 허용 뷰에 거래 번호가 없어 개별 건을 가려낼 수 없음. 역량 질문도 합계만 물음 | CQ-13, CQ-15, CQ-18 |
| `lab_metadata` | 클래스 | 제외 후보 | 변경. 업무 대상이 아닌 실습 환경 기준값임. 기준일을 정하는 출처로만 쓰임 | 없음 |

집계 뷰에서 새로 둔 클래스 둘

| 클래스 | 한 줄이 뜻하는 것 | 근거 뷰 | 관련 역량 질문 |
|---|---|---|---|
| `card:MonthlyUsage` 달별 사용 집계 | 카드 한 장의 한 달 승인 금액과 건수 | `app.monthly_usage` | CQ-13, CQ-18 |
| `card:MerchantMonthlyUsage` 가맹점 달별 사용 집계 | 카드 한 장이 한 달에 한 가맹점에서 쓴 승인 금액과 건수 | `app.merchant_usage` | CQ-15 |

이 둘은 원본 표에 같은 단위의 줄이 없어 판정표로는 나오지 않음. 뷰의 한 줄 단위에서 뽑았음.

관계 후보

| 관계 | 출발 | 도착 | 어디에서 나왔나 | 허용 뷰에서 읽는 법 |
|---|---|---|---|---|
| `card:holdsCard` 카드를 가짐 | `card:Member` | `card:Card` | `card.member_id` FK | 세션 조건으로 회원을 지정하면 `app.customer_cards`가 그 회원의 카드만 돌려줌 |
| `card:ofProduct` 어느 상품인가 | `card:Card` | `card:CardProduct` | `card.product_id`. 복합 FK가 `product_annual_fee`를 거쳐 `product`에 닿음 | `app.customer_cards`의 한 줄에 카드와 상품 키가 함께 있음 |
| `card:hasDelinquency` 연체 현황 | `card:Member` | `card:DelinquencyStatus` | `delinquency.member_id` FK | 세션 조건으로 회원 지정 후 `app.customer_delinquency` 조회 |
| `card:hasMonthlyUsage` 달별 사용 | `card:Card` | `card:MonthlyUsage` | 뷰의 `card_ref` | `app.monthly_usage`의 `card_ref`를 `app.customer_cards`의 `card_ref`와 맞춤 |
| `card:hasMerchantUsage` 가맹점 사용 | `card:Card` | `card:MerchantMonthlyUsage` | 뷰의 `card_ref` | `app.merchant_usage`의 `card_ref`를 같은 값으로 맞춤 |
| `card:atMerchant` 어느 가맹점 | `card:MerchantMonthlyUsage` | `card:Merchant` | `card_txn.merchant_id` FK가 뷰에서 가맹점 이름으로 펼쳐짐 | `app.merchant_usage`의 한 줄에 가맹점 이름과 업종이 함께 있음 |

FK 제약 6개 가운데 관계로 쓴 것은 3개(`card.member_id`, `card.product_id+brand`, `delinquency.member_id`)임.
나머지 3개(`card_txn.card_id`, `card_txn.merchant_id`, `product_annual_fee.product_id`)는 개별 거래가
범위 밖이거나 연회비를 속성으로 접었기 때문에 직접 관계로 쓰지 않고 집계 뷰를 거쳐 씀.

### ② 조회 가능성

| 후보 | 근거 뷰와 열 | 조회 가능한 값 | 부족한 정보 | 다른 뷰로 채울 수 있나 |
|---|---|---|---|---|
| `card:Member` | `app.customer_profile`(join_date, age_band), `app_internal.member_basic`(member_id) | 가입일, 연령대, 회원 키 | 고객군(segment_id) | 못 채움. 허용 뷰 어디에도 없음 |
| `card:Card` | `app.customer_cards`(card_ref, brand, issue_date, current_status, annual_fee), `app_internal.customer_cards_full`(card_id) | 카드 키, 브랜드, 발급일, 상태, 연회비 | 없음 | 해당 없음 |
| `card:CardProduct` | `app.customer_cards`(product_id, product_name, product_effective_date, is_product_effective_on_base_date) | 상품 키, 상품 이름, 시행일 | 가족카드 가능 여부와 규정 | 못 채우나 쓰는 역량 질문이 없음 |
| `card:DelinquencyStatus` | `app.customer_delinquency`(최근 1건), `app.customer_delinquency_history`(열두 달) | 기준월, 기준 시점, 연체 금액, 연체 일수, 열두 달 연체 월 수 | 없음 | 해당 없음 |
| `card:MonthlyUsage` | `app.monthly_usage` | 달, 기간 시작과 끝, 승인 금액, 건수 | 여섯 달을 넘는 달 | 못 채움. `customer_daily_usage`도 90일치뿐임 |
| `card:MerchantMonthlyUsage` | `app.merchant_usage` | 달, 가맹점 이름, 업종, 첫 승인일, 마지막 승인일, 승인 금액, 건수 | 없음 | 해당 없음 |
| `card:Merchant` | `app.merchant_usage`(merchant_name, category) | 가맹점 이름, 업종 | 가맹점 키(merchant_id) | 못 채우나 이름이 유일한지는 Step 6.3에서 확인 |
| `card:Transaction`(범위 밖) | 없음 | 없음 | 거래 번호, 거래 일시, 금액, 승인 코드 | 못 채움. 거래 클래스 필요, 개별 거래 조회 불가 |
| `lab_metadata`(제외) | `public.lab_metadata` 표를 앱 계정이 바로 읽을 수 있음 | 기준일 등 7개 설정 값 | 해당 없음 | 해당 없음 |

판단이 갈려 담당자에게 확인할 항목은 가정 B1에서 B8까지임. 그 가운데 B1, B2, B3이 설계 모양을 바꾸는
항목이고 나머지는 적는 방식에 관한 것임.

## 7. 한눈에 보는 그림

```mermaid
flowchart LR
  subgraph RDB["원본 표 (앱은 직접 읽지 않음)"]
    T_member[member]
    T_card[card]
    T_product[product]
    T_fee[product_annual_fee]
    T_delq[delinquency]
    T_txn[card_txn]
    T_merch[merchant]
    T_meta[lab_metadata<br/>제외 후보]
  end

  subgraph VIEW["앱에 허용된 업무 뷰"]
    V_prof[app.customer_profile]
    V_cards[app.customer_cards]
    V_month[app.monthly_usage]
    V_merch[app.merchant_usage]
    V_delq[app.customer_delinquency]
  end

  subgraph ONTO["온톨로지 클래스"]
    C_member((회원))
    C_card((카드))
    C_product((카드상품))
    C_delq((달별 연체 현황))
    C_month((달별 사용 집계))
    C_mu((가맹점 달별 사용 집계))
    C_merch((가맹점))
  end

  T_member --> V_prof --> C_member
  T_card --> V_cards --> C_card
  T_product --> V_cards
  T_fee --> V_cards
  V_cards --> C_product
  T_delq --> V_delq --> C_delq
  T_txn --> V_month --> C_month
  T_txn --> V_merch --> C_mu
  T_merch --> V_merch --> C_merch

  C_member -- 카드를 가짐 --> C_card
  C_card -- 어느 상품인가 --> C_product
  C_member -- 연체 현황 --> C_delq
  C_card -- 달별 사용 --> C_month
  C_card -- 가맹점 사용 --> C_mu
  C_mu -- 어느 가맹점 --> C_merch
```

연회비는 카드상품의 브랜드별 값이지만 허용 뷰가 합계 한 칸만 주므로 카드의 속성으로 접었음(가정 B1).
개별 거래와 실습 기준값은 그림에 클래스로 두지 않았음(가정 B3, B4).
