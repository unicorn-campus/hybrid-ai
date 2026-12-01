# 안전상비의약품 온톨로지 예제(초간단)

교재 1 ~ 20쪽의 온톨로지 개념만 쓰는 4시간 수업용 예제임.  
스키마는 `prompts/design-kg-schema-ontology.md`의 결과 파일 가운데 **인덱서와 검색기가 읽는 것만** 둠.

## 1. 폴더

| 폴더 | 내용 |
|------|------|
| `docs/` | 원천. CSV 3개(목록, 허가정보, 성분)와 e약은요 복약 안내 13건(`drug_guides/`) |
| `rdb/` | CSV를 적재하는 PostgreSQL(포트 5433). RDB 행은 그래프에 복제하지 않음 |
| `schema/` | 역량 질문(`competency_questions.md`), 문서 분할 규칙(`doc/drug_guide/unit_text_rules.json`) |
| `ttl/` | 온톨로지 원본(`drug.ttl`), Shape 3개(`shapes/`), 매핑표 3개(`maps/`) |

기존 예제(`hands-on/solutions/ontology/`)와 같은 나눔임. 프롬프트의 `{base_dir}`이 `schema/`, `{onto_dir}`이 `ttl/`임.

## 2. 일부러 두지 않은 파일

| 프롬프트 결과 파일 | 두지 않은 까닭 |
|--------------------|----------------|
| `doc/{doc}/graph_schema.json`, `schema.mmd` | 인덱서가 실행할 때 `ttl/`의 Shape에서 만듦 |
| `ttl/output/check_ttl.json` | 검사 도구의 실행 결과. 예제가 읽지 않음 |
| `crossing_points.json` | 연결 지점 CP-01 ~ CP-05가 `ttl/drug.ttl`에 같은 내용으로 있음 |
| `value_lists.json` | 코드 목록이 `ttl/drug.ttl`의 `skos:ConceptScheme`에, 허용 값이 `ttl/shapes/checks.ttl`에 있음 |
| `rdb/rdb_mapping.json`, `rdb_judgment.md` | 세션 조건과 업무 뷰가 없어 `ttl/shapes/rdb.ttl`의 테이블과 열 대응으로 충분함. 판정 까닭은 그 파일 머리말에 적음 |
| `review/`, `decisions.json`, `approval.json` 등 | 승인 과정의 기록. 결과 스키마가 아님 |

## 3. 그래프에 두는 것과 RDB에 두는 것

| 클래스 | 그래프 | RDB | 만드는 단계 |
|--------|:------:|:---:|-------------|
| `Product` 상비약 품목 | 키(`item_seq`)만 | 제품명, 업체, 허가 상태, 저장방법 | 문서 메타데이터 |
| `Ingredient` 성분 | 없음 | 성분표 | RDB 조회 |
| `EfficacyGroup` 효능군 | 4개 | 없음 | 코드 목록 |
| `AvoidTarget` 함께 쓰면 안 되는 것 | 있음 | 없음 | LLM 추출 |
| `NoUseGroup` 쓰면 안 되는 사람 | 있음 | 없음 | LLM 추출 |

LLM은 낱말 노드 두 가지만 뽑고, 관계는 모두 메타데이터와 매핑표로 채움.

## 4. 교재 개념과 이 예제의 자리

| 교재 개념 | 이 예제 | 파일 |
|-----------|---------|------|
| Link | 문서와 RDB를 품목기준코드로 이음 | `ttl/drug.ttl`의 `drug:CP-01` |
| Extract | LLM이 금지 대상 낱말만 뽑게 Shape로 지시 | `ttl/shapes/drug_guide.ttl`의 `sh:description` |
| Define | 클래스마다 해당 범위와 비해당 범위 | `ttl/drug.ttl`의 `drug:scopeIncludes`, `drug:scopeExcludes` |
| 동일 규칙 | 키 `drug:itemSeq` 값이 같으면 같은 품목 | `ttl/drug.ttl`의 `drug:key`, `drug:matchRule` |
| 분류 규칙(코드 목록) | 효능군 4가지, 허가 상태 3가지 | `ttl/drug.ttl`의 `skos:ConceptScheme` |
| 분류 규칙(매핑표) | 「아세트아미노펜 과립」, 「아세트아미노펜 (미분화)」를 「아세트아미노펜」으로 모음 | `ttl/maps/ingredient_name.ttl` |
| 개념 규칙 | 관계마다 출발과 도착 Class 하나씩 | `ttl/drug.ttl`의 `rdfs:domain`, `rdfs:range` |
| 역관계 | 두지 않음. 검색기가 거꾸로 걸음 | `ttl/drug.ttl`의 관계 절 주석 |
| 검사: 허용 값 | 효능군 4가지, 허가 상태 3가지 | `ttl/shapes/checks.ttl`의 `sh:in` |
| 검사: 허용 수 | 품목은 효능군 하나, 대상 낱말은 품목 하나 이상 | `ttl/shapes/checks.ttl`의 `sh:minCount`, `sh:maxCount` |
| 검사: 참조 무결성 | 목록이 가리키는 품목의 허가가 유지되는지 | `ttl/shapes/checks.ttl`의 `sh:sparql` |

## 5. 알려진 한계

- 목록의 타이레놀 계열 4품목은 허가가 끝난 코드를 가리키고, 현행 품목과 잇는 자료가 없음(CP-05)
- 「만 7세 이하의 소아」와 「만 7세 이하의 어린이」처럼 낱말이 다르면 노드가 둘로 남음(CQ-03)
- 성분 매핑표의 「판크레아틴장용과립」 행은 needs_review라 쓰지 않음
- 매핑표의 approved 행은 고시 분류와 e약은요 원문으로 정한 교육용 확정이며 담당자 승인을 받지 않음
