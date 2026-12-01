# 안전상비의약품 검색기

질문을 역량 질문(`schema/competency_questions.md`) 하나에 맞추고, 그 질문의 지식 경로대로 RDB와 그래프에서 근거를 모아 답하는 코드임.  
본체는 `search_drug.py` 하나이고, 인덱서의 `indexer/onto.py`(매핑표, 코드 목록 읽기)를 가져다 씀.  

## 1. 실행

ontology-simple 폴더에서 실행함. 가상환경은 기존 온톨로지 예제의 것을 씀.  
질문은 직접 넣지 않고 평가 문항 번호(`--qid`, E01 ~ E15)로 고름. 문항과 기대 답은 `data/eval_questions.json`에 있음.

```
../ontology/.venv/Scripts/python.exe retriever/search_drug.py --qid E03
../ontology/.venv/Scripts/python.exe retriever/search_drug.py --eval
../ontology/.venv/Scripts/python.exe retriever/search_drug.py --eval --no-expand
```

- `--no-expand`: 동의어(`skos:altLabel`)와 상위 개념(`skos:broader`)으로 넓히는 일을 끔. 온톨로지 적용 전과 견줄 때 씀.  
  결과는 `data/eval_result_no_expand.md`에 따로 남음(2026-12-02: 켬 15/15, 끔 11/15. 틀린 넷은 E04, E05, E14, E15)

- `--qid`: 그 문항 하나를 돌리고 끝에 기대 답과 견준 채점 줄(`[채점] … -> 맞음`)을 찍음. 대소문자는 가리지 않음  

- 필요한 것: 인덱서로 적재한 Neo4j 그래프, 실행 중인 RDB(`rdb/compose.yml`, localhost:5433), `secrets/.env`의 Groq와 Cohere 키  
- 질문마다 기록(JSON)이 `data/logs/`에 남음. `--eval`은 `data/eval_questions.json` 전체를 돌려 `data/eval_result.md`를 씀  
- Groq 호출은 한 번 실행에 50번을 넘기지 않음(질문 하나당 2번, 평가 15문항 30번)  

## 2. 단계

| 단계 | 함수 | 하는 일 | 교재 개념 |
|------|------|---------|-----------|
| R1 | `read_question` | Groq가 질문을 역량 질문 번호와 찾을 낱말(JSON)로 바꿈. 맞는 것이 없으면 「없음」 | 역량 질문, 지식 경로 |
| R2 | `find_item` | 제품명으로 RDB 허가정보에서 `item_seq`를 찾음(CQ-02, CQ-05) | 동일(CP-01) |
| R3 | `gather_evidence` | 역량 질문별 조회 차례대로 RDB와 그래프를 조회함. 「없음」이면 벡터 검색 상위 5개 | 지식 경로, CP-01 ~ CP-04 |
| R4 | `make_answer` | 품목을 제품명과 허가 상태로 바꾸고 근거만 써서 답함 | 근거 기반 답, CP-05 |

| 역량 질문 | 경로 | R3 함수 |
|-----------|------|---------|
| CQ-01 | DB 조회 | `by_ingredient`(성분 매핑표의 표기 변형을 SQL IN) |
| CQ-02 | DB와 문서의 조합 | `avoid_with`(금지 낱말, 성분, 효능군, 약효 분류를 하위 개념까지 펼침) |
| CQ-03 | 문서 검색 | `not_for`(사람 낱말을 동의어로 넓힌 뒤 NoUseGroup 낱말에서 찾음) |
| CQ-04 | DB 조회 | `expired`(허가 상태가 정상이 아닌 목록 품목) |
| CQ-05 | DB와 문서의 조합 | `storage`(저장방법과 S7 청크) |
| CQ-06 | DB와 문서의 조합 | `common_ingredient`(효능군 품목 모두에 포함된 성분) |

## 3. 벡터 검색 문법

Neo4j 2026.10에서 `db.index.vector.queryNodes`는 폐기 예고 알림이 나옴. 새 `SEARCH` 절을 씀.

```cypher
CYPHER 25 MATCH (node:DrugChunk)
SEARCH node IN (VECTOR INDEX drug_chunk_embedding FOR $v LIMIT 5) SCORE AS score
RETURN node.chunk_id, node.text ORDER BY score DESC
```

## 4. 알려진 한계

- 사용자가 쓴 낱말이 e약은요 표기와 다르면 못 찾음(예: 「임산부」는 문서의 「임부」와 다름). 폴백 검색은 없음  
- 제품명이 여럿에 맞으면 `item_seq`가 가장 작은 품목 하나만 씀(맞은 품목은 답에 밝힘)  
- 답 문장은 LLM이 쓰므로 후보 품목 목록은 코드가 정한 것과 같지만, 문장 속 금지 낱말 나열은 일부만 적을 수 있음  
- 평가의 정답 여부는 찾은 품목, 성분, 근거 청크 ID로 가림. 답 문장의 표현은 자동으로 채점하지 않음  
