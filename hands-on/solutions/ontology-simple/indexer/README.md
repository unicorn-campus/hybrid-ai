# 안전상비의약품 인덱서

e약은요 13건을 읽어 Neo4j 그래프로 만드는 코드임.  
파일은 둘이고, 규칙은 코드가 아니라 `ttl/` 파일에 적혀 있음.  

| 파일 | 하는 일 |
|------|---------|
| `onto.py` | Turtle 읽기. Shape, LLM 지시(GraphSchema), 매핑표 approved 행, 이름 단계 실행, 검사 Shape 고르기 |
| `index_drug.py` | 단계 함수 7개를 위에서 아래로 읽으면 됨. 순서는 `main`이 정함 |

## 1. 실행

ontology-simple 폴더에서 실행함. 가상환경은 기존 온톨로지 예제의 것을 씀.

```
../ontology/.venv/Scripts/python.exe indexer/index_drug.py                  전체(적재까지)
../ontology/.venv/Scripts/python.exe indexer/index_drug.py --until split    나누기까지 하고 멈춤(적재 안 함)
../ontology/.venv/Scripts/python.exe indexer/index_drug.py --sample 3       LLM 추출 청크 3개만(적재 안 함)
../ontology/.venv/Scripts/python.exe indexer/index_drug.py --no-cache       LLM 응답 캐시를 읽지 않음
```

- `--until`은 `read, split, extract, fill, merge, check` 가운데 하나임  
- 필요한 것: `secrets/.env`의 `GROQ_API_KEY`, `COHERE_API_KEY`, `backing-services/neo4j/.env`의 `NEO4J_PASSWORD`, 실행 중인 Neo4j  
- LLM 응답은 `data/llm_cache.json`에 남아 다시 돌릴 때 Groq를 부르지 않음. 키는 청크 본문과 스키마의 SHA-256임  
- Groq 호출은 한 번 실행에 60번을 넘기지 않음  

## 2. 단계와 교재 개념

| 단계 | 함수 | 하는 일 | 교재 개념 |
|------|------|---------|-----------|
| 1 | `read_ontology` | Turtle에서 클래스, Shape, LLM 지시(GraphSchema), 매핑표를 읽음 | 개념, Define, Extract 지시 |
| 2 | `split_documents` | 문서 13건을 `## 질문` 절 하나당 청크 하나로 나눔(91개) | 청킹 |
| 3 | `extract_entities` | 금지 절 S3, S4, S5(39개) 가운데 글이 있는 27개에서 LLM이 낱말 노드 두 가지만 뽑고 가지치기함. 빈 절 12개는 부르지 않음 | Extract |
| 4 | `fill_graph` | 코드 목록, 메타데이터, 매핑표로 나머지 노드, 속성, 관계를 채움 | 분류 |
| 5 | `merge_graph` | 이름 단계(`drug:nameSteps`)를 적용한 키가 같은 노드를 하나로 합침 | 동일 |
| 6 | `check_graph` | `checks.ttl`의 `그래프` 범위 규칙으로 SHACL 검사함 | 검사(허용 값, 허용 수) |
| 7 | `load_graph` | 이 예제의 노드만 지우고 Neo4j에 적재, 벡터 인덱스 `drug_chunk_embedding` 생성 | 적재 |

LLM은 `AvoidTarget`과 `NoUseGroup`의 낱말만 뽑고, 관계는 만들지 않음. 4단계가 만듦.

| 만드는 것 | 어디서 |
|-----------|--------|
| `EfficacyGroup` 4개 | 코드 목록 `drug:EfficacyGroupScheme` |
| `Product` | 청크 메타데이터의 `item_seq` |
| `IN_GROUP` | 품목 효능군 매핑표(`item_seq`로 찾음) |
| `AVOID_WITH`, `NOT_FOR` | 같은 청크에서 뽑힌 노드마다 그 청크의 품목에서 이음 |
| `REFERS_TO_GROUP`, `mentions_ingredient`, `mentions_class` | 효능군 낱말 매핑표, 성분 매핑표, 약효 분류 코드 목록의 이름(낱말 안에서 긴 이름부터 부분 일치) |

## 3. 결과 파일

| 파일 | 내용 |
|------|------|
| `data/run_report.json` | 단계별 걸린 시간과 건수, LLM 호출 수, 검사 위반 목록 |
| `data/graph.json` | 적재 직전 그래프(합친 노드와 관계) |
| `data/llm_cache.json` | LLM 응답 캐시 |

## 4. Neo4j에 만들어지는 것

- 라벨: `Product`, `EfficacyGroup`, `AvoidTarget`, `NoUseGroup`(모두 `__DrugEntity__` 표시 라벨 함께), `DrugChunk`, `DrugDocument`  
- 관계: `IN_GROUP`, `AVOID_WITH`, `NOT_FOR`, `REFERS_TO_GROUP`, `FROM_CHUNK`, `FROM_DOCUMENT`, `NEXT_CHUNK`  
- 다시 적재할 때 지우는 것은 `__DrugEntity__`, `DrugChunk`, `DrugDocument` 노드뿐임. 다른 예제 노드는 건드리지 않음  
- 같은 이름의 벡터 인덱스가 다른 차원으로 이미 있으면 아무것도 지우지 않고 멈춤  

확인용 Cypher 예:

```cypher
MATCH (p:Product {item_seq: '196800036'})-[:AVOID_WITH]->(t)
OPTIONAL MATCH (t)-[:REFERS_TO_GROUP]->(g)
RETURN t.target_name, t.mentions_ingredient, g.group_name
```
