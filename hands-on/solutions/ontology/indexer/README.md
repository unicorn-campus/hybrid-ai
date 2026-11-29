# 온톨로지 인덱싱 실습

이 예제는 승인된 온톨로지(Turtle)를 읽어 RAG 실습의 청크로 Neo4j 지식 그래프와 OpenSearch 인덱스를 함께 만듭니다.  
뼈대는 [GraphRAG 인덱싱 실습](../../graphrag/indexer/README.md)과 같고,  
그래프의 모양과 채우는 방법과 검사를 손으로 쓴 스키마 대신 온톨로지에서 읽는 점이 다릅니다.

## 1. GraphRAG 예제와 무엇이 다른가

| 단계 | GraphRAG 예제 | 이 예제 |
|---|---|---|
| 스키마 | 손으로 쓴 `graph_schema.json` | Turtle 의 Shape 에서 만듦(1단계) |
| 추출 청크 | 조항 제목 규칙 | 분할 규칙 `schema/doc/{doc}/unit_text_rules.json` |
| LLM 추출 | 모든 문서 종류 | 약관은 부르지 않음(`card:llmExtraction false`) |
| LLM 이 뽑지 않는 값 | 머리줄로 LLM 에게 줌 | 채우는 방법(`card:fill`)대로 채움(2단계) |
| 가지치기 | 스키마 밖만 지움 | 값이 빠지면 지우는 제약도 씀(3단계) |
| 같은 대상 합치기 | Neo4j 에서 고유 속성 값이 같으면 합침 | 대표 이름 규칙과 키로 합침(4단계) |
| 검사 | 청크 ID 비교만 | 검사 틀(SHACL)로 검사(5단계) |
| 알려진 한계 | 없음 | 승인 기록의 '믿지 말 것' 클래스와 속성은 그래프에 넣지 않음 |

그 밖의 단계(세대 관리, 임베딩, 커뮤니티 요약, 검색엔진 색인, 검증, 게시)는 GraphRAG 예제의 코드를 옮겨 씁니다.  
RDB 쪽 클래스 7개(회원 카드, 달별 사용 집계 등)는 그래프에 싣지 않습니다. RDB 행은 업무 뷰에서 그때그때 읽습니다.

## 2. 온톨로지 핵심 5단계

교육생은 `my_onto.py` 의 빈칸 10곳만 채웁니다. 나머지는 강사 코드가 합니다.

| 단계 | 함수 | 읽는 온톨로지 낱말 | 하는 일 | 빈칸 |
|---|---|---|---|---|
| 1 스키마 | `build_doc_schema` | `sh:datatype`, `sh:class`, `card:keyOrder` | Shape 를 GraphSchema 로 | 1, 2 |
| 2 값 채우기 | `fill_value`, `fill_nodes_of`, `fill_unit` | `card:fill`, `card:fillRegex`, `card:nodeMadeBy` | 세 방법으로 채움 | 3, 4, 5 |
| 3 걸러내기 | `make_prune_constraints`, `prune_graph` | `card:pruneIfMissing` | EXISTENCE 제약을 만들고 가지치기함 | 6, 7 |
| 4 합치기 | `merge_key` | `card:nameProperty`, `card:nameSteps`, `card:keyOrder` | 대표 이름을 고르고 키로 같은 대상을 모음 | 8, 9 |
| 5 검사하기 | `check_doc` | `shapes/{doc}.ttl`, `shapes/checks.ttl` | 그 문서 종류의 Shape 와 공통 검사로 검사 | 10 |

빈칸 하나하나에는 무엇을 쓰고 왜 그런지가 주석으로 적혀 있습니다.  
강사 답은 `core_onto.py` 의 같은 이름 함수와 `my_onto.answer.py` 에 있습니다.

### 2.1 채우는 방법 세 가지

| `card:fill` | 값을 어디서 읽나 | 예 |
|---|---|---|
| LLM 추출 | LLM 이 본문에서 뽑음 | 혜택 방식, 고객 요청 문장 |
| 메타데이터 | 청크 메타데이터 칸, 분할 규칙이 읽은 항목 키, 또는 본문에 규칙 식(`card:fillRegex`) | 상담 번호, 항목 키, 상담 주제 |
| 맞추기 표 | `ttl/maps/*.ttl` 의 승인된 줄(`card:rowStatus "approved"`) | 고객군, 상담이 말한 카드상품 |

`card:nodeMadeBy "채우는 단계"` 가 달린 클래스(상담, 회원, 카드상품, 상담 주제)는 채우는 단계가 노드를 만듭니다.  
LLM 이 만든 같은 라벨의 노드는 버리고, 거기 걸린 관계는 같은 추출 청크의 채운 노드로 옮깁니다.

## 3. 실행 전 확인

- 가상환경: 상위 `ontology` 폴더의 `.venv`(아래 3.1)
- 저장소 루트 `secrets/.env` 의 `GROQ_API_KEY`, `COHERE_API_KEY`, `backing-services/neo4j/.env` 의 `NEO4J_PASSWORD`
- RAG 실습 결과 `hands-on/solutions/rag/indexing/data/chroma`
- Neo4j(APOC, GDS 포함)와 OpenSearch 컨테이너(GraphRAG 예제와 같은 것)

### 3.1 가상환경(처음 한 번)

```powershell
cd hands-on\solutions\ontology
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Git Bash 에서는 `source .venv/Scripts/activate` 로 활성화합니다.

### 3.2 백킹 서비스

```powershell
cd backing-services
docker compose -f neo4j/compose.yml up -d
docker compose -f opensearch/compose.yml up -d
```

## 4. 실행

가상환경을 켠 터미널에서 `indexer` 폴더로 이동합니다. `{별명}` 은 본인의 영문 별명으로 바꿉니다.

```bash
cd indexer
python selftest_onto.py                          # LLM 과 DB 없이 자체 시험
python index_onto.py --run {별명}-s1 --sample 10   # 표본: 문서 종류마다 10건(게시하지 않음)
python index_onto.py --run {별명}-f1               # 전체 실행과 게시
python check_onto.py                             # 만든 그래프 확인(읽기만 함)
```

전체 실행은 혜택 안내서와 상담 기록의 본문 추출 청크마다 Groq 를 한 번씩 부릅니다(약 380번).  
커뮤니티 요약도 묶음마다 한 번씩 부릅니다. 한 번 실행의 호출 상한은 700번이며 넘을 것 같으면 멈춥니다.

### 4.1 교육생 코드로 실행

```bash
python index_onto.py --run {별명}-o1 --mine --until o1
```

`--mine` 이면 `my_onto.py` 를 씁니다. 파일이 없으면 `my_onto.template.py` 를 복사해 만듭니다.  
LLM 응답은 앞 세대의 것을 다시 쓸 수 있습니다. 스키마가 강사 것과 같으면 LLM 을 다시 부르지 않습니다.

```bash
python index_onto.py --run {별명}-m1 --mine --reuse data/generations/{강사 세대 ID}
```

### 4.2 단계별 결과 보기

`--until` 은 그 단계에서 멈추고 결과를 화면과 `data/generations/{세대}/stages/{단계}.json` 에 남깁니다.  
멈추면 검증과 게시는 하지 않으므로 활성 세대는 그대로입니다.

| 값 | 단계 | 값 | 단계 |
|---|---|---|---|
| `o1` | 1단계 스키마 | `o5` | 5단계 검사 |
| `k1` | 추출 청크 나누기 | `k4` | Neo4j 적재 |
| `k2` | LLM 추출 | `k6` | 설명 임베딩 |
| `o2` | 2단계 채우기 | `k8` | 커뮤니티 요약 |
| `o3` | 3단계 걸러내기 | `s1`, `s2`, `s3` | 검색엔진 임베딩, 키워드 분석, 적재 |
| `o4` | 4단계 합치기 | | |

## 5. 다른 예제와 나누는 방법

같은 Neo4j 와 OpenSearch 를 GraphRAG 예제와 함께 쓰므로 이름을 모두 따로 둡니다.

| 대상 | GraphRAG 예제 | 이 예제 |
|---|---|---|
| 세대 ID | `gen-lab-...` | `gen-onto-...` |
| 엔티티 공통 라벨 | `__Entity__` | `__OntoEntity__` |
| 청크 노드, 커뮤니티 노드 | `Chunk`, `Community` | `OntoChunk`, `OntoCommunity` |
| 벡터 인덱스 | `kg_entity_embedding`, `kg_community_embedding` | `onto_entity_embedding`, `onto_community_embedding` |
| 검색엔진 인덱스 | `card_chunks-{세대}` | `onto_chunks-{세대}` |
| 활성 세대 파일 | `graphrag/indexer/data/active_generation.json` | `ontology/indexer/data/active_generation.json` |

다시 실행할 때 지우는 것은 이 예제의 같은 세대 ID 를 가진 노드와 그 세대의 검색엔진 인덱스뿐입니다.  
Neo4j 쓰기는 `__Entity__` 라벨을 붙이는 `Neo4jWriter` 대신 Cypher 로 직접 합니다.

## 6. 파일

| 파일 | 내용 |
|---|---|
| `index_onto.py` | 실행 파일. 설정값, 저장소 접속, LLM 과 임베딩 호출, 단계 순서 |
| `core_onto.py` | 온톨로지 강사 코드(Turtle 읽기, 분할, 추출, 핵심 5단계 강사 답, 합치기, 검사 도구) |
| `core_common.py` | 온톨로지와 상관없는 강사 코드(GraphRAG 예제에서 옮김) |
| `my_onto.template.py`, `my_onto.answer.py` | 교육생 실습 뼈대와 답 |
| `stage_view.py` | `--until` 단계 보기 |
| `check_onto.py` | 만든 그래프 확인(읽기 전용) |
| `selftest_onto.py` | 자체 시험(LLM, DB 없음) |
| `kr_tokenizer.py` | 키워드 분석(GraphRAG 예제와 같은 파일) |

실행 결과는 `data/` 아래에 남고 Git 에 올리지 않습니다.  
세대마다 `llm_raw.json`(LLM 응답 원문), `unit_results.json`(채우고 걸러낸 결과), `merged_graph.json`(합친 그래프),  
`build_report.json`(단계별 수치)이 생깁니다.

## 7. 다루지 않는 것

- 개인정보 형태가 있는 상담 청크 2건(`D3-0028`, `D3-0048`)은 LLM 에 보내지 않고 그래프와 검색엔진에도 넣지 않습니다
- 알려진 한계 2건(피해 달라는 안내 클래스와 관계, 상담사 제안의 받아들임 속성)은 그래프에 넣지 않습니다
- 본문이 아닌 쪽(표지, 차례, 찾아보기 등)에는 노드를 만들지 않고 LLM 에도 보내지 않습니다
