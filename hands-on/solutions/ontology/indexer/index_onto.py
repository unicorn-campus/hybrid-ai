"""온톨로지 인덱싱 예제 main: 승인된 온톨로지(Turtle)를 읽어 문서를 지식 그래프로 만들고 검색엔진에 색인함.

흐름: ① 세대 ID 발급 → ② 공통 단계 → ③ 인덱스 구축 → ④ 검증 → ⑤ 게시 (graphrag/indexer/index_graph.py 와 같은 뼈대)
  ③ KG 구축: O1 스키마 → K1 추출 청크 → K2 LLM 추출 → O2 채우기 → O3 걸러내기 → O4 합치기 → O5 검사
             → K4 Neo4j 적재 → K6 설명 임베딩 → K8 커뮤니티 요약
  ③ 검색엔진 인덱싱: S1 임베딩 → S2 키워드 분석 → S3 적재
O1 ~ O5 가 온톨로지 핵심 5단계임(교육생 실습 my_onto.py, 강사 답 core_onto.py).
GraphRAG 예제와 다른 점: 스키마를 손으로 쓴 graph_schema.json 대신 Turtle 의 Shape 에서 만들고, LLM 이 뽑지 않는 값은
채우는 방법(card:fill)대로 채우며, 같은 대상은 대표 이름 규칙(card:nameSteps)으로 합치고, 검사 틀(SHACL)로 검사함.

실행(이 폴더에서):
  ../.venv/Scripts/python.exe index_onto.py --run {별명}-s1 --sample 10   문서 종류마다 10건만(표본, 게시하지 않음)
  ../.venv/Scripts/python.exe index_onto.py --run {별명}-f1               전체
옵션: --mine(교육생 코드), --until {단계}(그 단계에서 멈춰 결과를 보여 줌), --reuse {세대 폴더}(LLM 응답 다시 쓰기),
      --skip-communities(K8 생략), --full-reindex(사전 검사 무시)
"""

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chromadb
import neo4j
from dotenv import dotenv_values
from langchain_cohere import CohereEmbeddings
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from neo4j_graphrag.components.schema import GraphSchema
from opensearchpy import OpenSearch, helpers


def use_student_code(student_module: str) -> bool:
    """--mine 이면 교육생 파일(my_onto.py)로 돌림. 파일이 없으면 뼈대(my_onto.template.py)를 복사해 만듦."""
    if "--mine" not in sys.argv:
        return False
    folder = Path(__file__).resolve().parent
    student_path = folder / f"{student_module}.py"
    if not student_path.exists():
        shutil.copyfile(folder / f"{student_module}.template.py", student_path)
        print(f"[--mine] {student_path.name} 이 없어 {student_module}.template.py 를 복사해 만듦")
    return True


if use_student_code("my_onto"):
    import my_onto as steps  # 교육생 코드(--mine): 핵심 5단계
else:
    import core_onto as steps  # 강사 코드(기본)
import core_common as common
import core_onto
import kr_tokenizer
import stage_view
from stage_view import node_line, short

sys.stdout.reconfigure(encoding="utf-8")
logging.getLogger("neo4j_graphrag").setLevel(logging.ERROR)
logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)

# ---------------------------------------------------------------------------
# 설정값
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent  # indexer 폴더
ROOT_DIR = BASE_DIR.parents[3]  # indexer → ontology → solutions → hands-on → 저장소 루트
DATA_DIR = BASE_DIR / "data"
GENERATIONS_DIR = DATA_DIR / "generations"
ACTIVE_FILE = DATA_DIR / "active_generation.json"  # 이 예제의 활성 세대 파일(GraphRAG 예제와 따로)

# 승인된 온톨로지와 실행 계약. 읽기만 함
TTL_DIR = ROOT_DIR / "hands-on" / "solutions" / "ontology" / "ttl"
SCHEMA_DIR = ROOT_DIR / "hands-on" / "solutions" / "ontology" / "schema"

# 원천: RAG 실습이 만든 Chroma. 읽기만 함
CHROMA_DIR = ROOT_DIR / "hands-on" / "solutions" / "rag" / "indexing" / "data" / "chroma"
COLLECTION_NAME = "card_docs"
# 다루지 않는 청크: 설계 Phase 1 승인(개인정보 형태가 있어 외부 LLM 으로 보내지 않음). 그래프와 검색엔진에도 넣지 않음
EXCLUDED_CHUNKS = {"D3-0028", "D3-0048"}

ALIASES_APPROVED_PATH = ROOT_DIR / "hands-on" / "solutions" / "rag" / "indexing" / "aliases_approved.json"
LEXICAL_RULES = "rag-core_indexing-v1"

SECRETS_PATH = ROOT_DIR / "secrets" / ".env"  # GROQ_API_KEY, COHERE_API_KEY
NEO4J_ENV_PATH = ROOT_DIR / "backing-services" / "neo4j" / ".env"
NEO4J_URI = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.environ.get("NEO4J_USER", "neo4j")
OPENSEARCH_URL = os.environ.get("OPENSEARCH_URL", "http://127.0.0.1:9200")
NEO4J_CONNECT_TIMEOUT = 30

# 세대와 인덱스 이름. GraphRAG 예제(gen-lab-, card_chunks-, kg_entity_embedding)와 겹치지 않음
GENERATION_TAG = "onto"
INDEX_PREFIX = "onto_chunks"
ENTITY_INDEX = "onto_entity_embedding"
COMMUNITY_INDEX = "onto_community_embedding"

# LLM: 설계 시험과 같은 설정(Groq gpt-oss-120b, 출력 한도 16,000, 온도 0, JSON 모드 끔, 제한 시간 180초)
LLM_MODEL = "openai/gpt-oss-120b"
LLM_MAX_TOKENS = 16000
LLM_TIMEOUT = 180
LLM_FORMAT_RETRIES = 2  # 형식 오류는 같은 입력으로 두 번까지 다시 부름
LLM_CONCURRENCY = 2
GROQ_CALL_LIMIT = 700  # 한 번 실행의 Groq HTTP 호출 상한(다시 부른 것과 429 뒤 다시 부른 것 포함)

EMBEDDING_MODEL = "embed-v5.0-fast"
EMBED_DIMENSION = 2048
EMBED_BATCH_SIZE = 96
BM25_K1 = 1.5
BM25_B = 0.75

COMMUNITY_SEED = 42
COMMUNITY_MIN_SIZE = 3
COMMUNITY_MAX_ENTITIES = 120
REPORT_VERSION = "v1"

META_FIELDS = ("doc_key", "doc_type", "access_level", "source", "chroma_id", "card_id", "card_name",
               "record_id", "channel", "consult_date", "member_pseudo_id")

REPORT_SYSTEM = ("너는 카드사 상담 지원용 지식 그래프의 묶음(커뮤니티)을 요약하는 분석가다. 주어진 엔티티와 관계만 근거로 쓰고, "
                 "없는 사실을 지어내지 않는다. 반드시 JSON 하나로만 답한다.")
REPORT_USER = """아래는 지식 그래프에서 서로 촘촘히 이어진 엔티티 묶음이다.
이 묶음이 무엇에 관한 것인지 상담사가 한눈에 알 수 있게 요약 보고서를 써라.

출력 형식(JSON):
{{"title": "묶음의 주제를 한 줄로(40자 이내)",
  "summary": "묶음 전체를 3 ~ 5문장으로 요약",
  "findings": [{{"text": "핵심 사실 한 문장", "entities": ["근거 엔티티 번호, 예: e3"]}}]}}
findings는 3 ~ 6개. 각 사실의 entities에는 근거가 된 엔티티 번호를 1개 이상 넣는다.
title, summary, findings의 text에는 e1 같은 엔티티 번호를 쓰지 말고 내용으로 풀어 쓴다. 번호는 entities 칸에만 쓴다.

엔티티:
{entities}

관계:
{relations}"""
ENTITY_REF = re.compile(r"\s*\(?\be\d+(?:\s*(?:~|-|,|와|및)\s*e?\d+)*\)?")


# ---------------------------------------------------------------------------
# 작은 도구
# ---------------------------------------------------------------------------
def log(message: str) -> None:
    print(time.strftime("%H:%M:%S"), message, flush=True)


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(temp, path)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_secret(name: str) -> str:
    values = dotenv_values(SECRETS_PATH) if SECRETS_PATH.exists() else {}
    value = (values.get(name) or "").strip()
    if not value:
        raise SystemExit(f"{SECRETS_PATH}에 {name}=... 줄이 필요함(키는 강사에게 받음)")
    return value


def neo4j_password() -> str:
    password = os.environ.get("NEO4J_PASSWORD")
    if not password and NEO4J_ENV_PATH.exists():
        password = (dotenv_values(NEO4J_ENV_PATH).get("NEO4J_PASSWORD") or "").strip()
    if not password:
        raise SystemExit(f"Neo4j 비밀번호가 없음: 환경변수 NEO4J_PASSWORD 또는 {NEO4J_ENV_PATH}에 NEO4J_PASSWORD=...")
    return password


def neo4j_driver():
    return neo4j.GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, neo4j_password()),
                                      connection_timeout=NEO4J_CONNECT_TIMEOUT)


def opensearch_client() -> OpenSearch:
    return OpenSearch(hosts=[OPENSEARCH_URL], timeout=60, max_retries=3, retry_on_timeout=True)


def index_name(generation: str) -> str:
    return f"{INDEX_PREFIX}-{generation}"


def make_chat() -> ChatGroq:
    """설계 시험과 같은 설정의 ChatGroq. 429 와 재시도는 core_onto.chat_once 가 세며 맡음(max_retries 0)."""
    return ChatGroq(model=LLM_MODEL, api_key=read_secret("GROQ_API_KEY"), temperature=0, max_tokens=LLM_MAX_TOKENS,
                    timeout=LLM_TIMEOUT, max_retries=0)


_embedder = None


def embed_texts(texts: list[str]) -> list[list[float]]:
    """글 목록을 Cohere 로 임베딩함(96건씩)."""
    global _embedder
    if not texts:
        return []
    if _embedder is None:
        _embedder = CohereEmbeddings(model=EMBEDDING_MODEL, cohere_api_key=read_secret("COHERE_API_KEY"), max_retries=5)
    vectors = []
    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        vectors.extend(_embedder.embed_documents(texts[start:start + EMBED_BATCH_SIZE]))
    if vectors and len(vectors[0]) != EMBED_DIMENSION:
        raise SystemExit(f"임베딩 차원이 설정과 다름: {len(vectors[0])} != {EMBED_DIMENSION}")
    return vectors


def config_signature(onto: core_onto.Ontology) -> str:
    """설정 지문: 승인본 Turtle, 승인 기록, 분할 규칙, LLM, 임베딩, BM25, 토큰화 규칙, 별칭이 바뀌면 달라짐."""
    for doc in onto.docs():
        onto.rules(doc)  # 분할 규칙 지문을 onto.sha256 에 채움
    parts = [f"{k}={v}" for k, v in sorted(onto.sha256.items())]
    parts += [LLM_MODEL, str(LLM_MAX_TOKENS), EMBEDDING_MODEL, str(EMBED_DIMENSION), str(BM25_K1), str(BM25_B),
              LEXICAL_RULES, ",".join(sorted(EXCLUDED_CHUNKS))]
    if ALIASES_APPROVED_PATH.exists():
        parts.append(sha256_file(ALIASES_APPROVED_PATH))
    return common.sha256_text("|".join(parts))


def schema_signature(schema: dict) -> str:
    """LLM 응답을 다시 쓸 수 있는지 가르는 지문: 추출기에 준 스키마와 LLM 설정."""
    return common.sha256_text(json.dumps(schema, ensure_ascii=False, sort_keys=True) + f"|{LLM_MODEL}|{LLM_MAX_TOKENS}|t0|json-off")


# ---------------------------------------------------------------------------
# 시작 검사
# ---------------------------------------------------------------------------
def check_environment(driver, os_client: OpenSearch, want_communities: bool) -> bool:
    read_secret("GROQ_API_KEY")
    read_secret("COHERE_API_KEY")
    log("시작 검사: 키 2개 있음(secrets/.env)")
    try:
        records, _, _ = driver.execute_query("RETURN apoc.version() AS apoc")
        log(f"시작 검사: Neo4j 접속 {NEO4J_URI}, APOC {records[0]['apoc']}")
    except Exception as error:
        raise SystemExit(f"Neo4j 접속 또는 APOC 확인 실패({NEO4J_URI}): {type(error).__name__}\n"
                         "  → backing-services 폴더에서 docker compose -f neo4j/compose.yml up -d")
    gds_ok = True
    try:
        records, _, _ = driver.execute_query("RETURN gds.version() AS gds")
        log(f"시작 검사: GDS {records[0]['gds']}")
    except Exception:
        gds_ok = False
        if want_communities:
            log("시작 검사: GDS가 없어 K8 커뮤니티 요약을 건너뜀")
    records, _, _ = driver.execute_query(
        "SHOW VECTOR INDEXES YIELD name, options RETURN name, options.indexConfig['vector.dimensions'] AS dim")
    for record in records:
        if record["name"] in (ENTITY_INDEX, COMMUNITY_INDEX) and record["dim"] != EMBED_DIMENSION:
            raise SystemExit(f"Neo4j에 {record['name']} 인덱스가 {record['dim']}차원으로 이미 있음(이 실습은 {EMBED_DIMENSION}차원)")
    try:
        info = os_client.info()
        log(f"시작 검사: OpenSearch 접속 {OPENSEARCH_URL}, 버전 {info['version']['number']}")
    except Exception as error:
        raise SystemExit(f"OpenSearch 접속 실패({OPENSEARCH_URL}): {type(error).__name__}\n"
                         "  → backing-services 폴더에서 docker compose -f opensearch/compose.yml up -d")
    return gds_ok


# ---------------------------------------------------------------------------
# ② 공통 단계
# ---------------------------------------------------------------------------
def read_chroma_rows() -> list[dict]:
    """RAG 실습 Chroma 에서 본문과 메타데이터를 chroma_id 순서로 읽음. 다루지 않는 청크는 뺌."""
    if not (CHROMA_DIR / "chroma.sqlite3").exists():
        raise SystemExit(f"RAG 실습 Chroma가 없음: {CHROMA_DIR}")
    collection = chromadb.PersistentClient(path=str(CHROMA_DIR)).get_collection(COLLECTION_NAME)
    result = collection.get(include=["documents", "metadatas"])
    rows = [{"chroma_id": i, "text": t, "metadata": dict(m)}
            for i, t, m in zip(result["ids"], result["documents"], result["metadatas"]) if i not in EXCLUDED_CHUNKS]
    rows.sort(key=lambda row: row["chroma_id"])
    return rows


def read_active() -> dict | None:
    return load_json(ACTIVE_FILE) if ACTIVE_FILE.exists() else None


def clean_leftovers(driver, os_client: OpenSearch, generation: str, kg: bool, search: bool) -> None:
    """같은 실행 이름으로 다시 돌릴 때 이 세대(이 예제가 만든 것)의 노드와 검색엔진 인덱스만 지움."""
    deleted = 0
    if kg:
        while True:
            records, _, _ = driver.execute_query(
                "MATCH (n {generation: $g}) WITH n LIMIT 10000 DETACH DELETE n RETURN count(*) AS n", g=generation)
            if records[0]["n"] == 0:
                break
            deleted += records[0]["n"]
    dropped = search and os_client.indices.exists(index=index_name(generation))
    if dropped:
        os_client.indices.delete(index=index_name(generation))
    if deleted or dropped:
        log(f"① 같은 세대의 흔적을 지움(재실행): 노드 {deleted}개, 검색엔진 인덱스 {'1개' if dropped else '없음'}")


def pick_sample(units: list[dict], per_doc: int) -> list[dict]:
    """표본: 문서 종류마다 본문 추출 청크 per_doc개를 고르게(같은 간격으로) 고름."""
    picked = []
    for doc in sorted({u["doc"] for u in units}):
        body = [u for u in units if u["doc"] == doc and u["body"]]
        step = max(1, len(body) // per_doc)
        picked += body[::step][:per_doc]
    return picked


# ---------------------------------------------------------------------------
# K2 LLM 추출(앞 결과 다시 쓰기)
# ---------------------------------------------------------------------------
def k2_extract(units: list[dict], onto, schemas: dict, previous: dict | None, budget) -> tuple[dict, dict]:
    """LLM 추출을 하는 문서 종류의 본문 추출 청크만 Groq 에 보냄. 같은 문서 종류, 본문 해시, 스키마 지문이면 앞 응답을 다시 씀.

    반환값: ({unit_id: {"content" 또는 "error", "tries", "reused"}}, 요약).
    """
    cache = {}
    for row in (previous or {}).get("units", []):
        if "content" in row:
            cache[(row["doc"], row["text_hash"], row["schema_signature"])] = row
    signatures = {doc: schema_signature(schema) for doc, schema in schemas.items()}
    out, todo = {}, []
    for unit in units:
        if not (unit["body"] and onto.llm_extraction(unit["doc"])):
            continue
        if unit["meta"]["chroma_id"] in EXCLUDED_CHUNKS:  # 안전장치: 다루지 않는 청크는 보내지 않음
            raise SystemExit(f"다루지 않는 청크가 섞임: {unit['unit_id']}")
        hit = cache.get((unit["doc"], unit["text_hash"], signatures[unit["doc"]]))
        base = {"unit_id": unit["unit_id"], "doc": unit["doc"], "text_hash": unit["text_hash"],
                "schema_signature": signatures[unit["doc"]]}
        if hit:
            out[unit["unit_id"]] = {**base, "content": hit["content"], "tries": 0, "reused": True}
        else:
            todo.append((unit, base))
    log(f"[K2] LLM 추출 {len(todo)}건, 앞 응답 재사용 {len(out)}건 (동시 {LLM_CONCURRENCY}건, 호출 상한 {budget.limit}번)")
    if len(todo) > budget.limit:
        raise SystemExit(f"추출할 청크 {len(todo)}건이 호출 상한 {budget.limit}번을 넘음: 멈춤")
    if todo:
        chat = make_chat()
        graph_schemas = {doc: GraphSchema.model_validate(json.loads(json.dumps(schema))) for doc, schema in schemas.items()}

        def work(item):
            unit, base = item
            return {**base, **core_onto.extract_unit(unit, graph_schemas[unit["doc"]], chat, budget, LLM_FORMAT_RETRIES),
                    "reused": False}

        done = 0
        with ThreadPoolExecutor(max_workers=LLM_CONCURRENCY) as pool:
            for row in pool.map(work, todo):
                out[row["unit_id"]] = row
                done += 1
                if done % 20 == 0:
                    log(f"[K2] {done}/{len(todo)}건 추출 (Groq 호출 누계 {budget.http}번)")
    new_rows = [r for r in out.values() if not r["reused"]]
    summary = {"sent": len(todo), "reused": len(out) - len(todo), "failed": sum(1 for r in out.values() if "error" in r),
               "tries": sum(r["tries"] for r in new_rows),
               "format_retries": sum(max(0, r["tries"] - 1) for r in new_rows),
               "groq_http": budget.http, "retries_429": budget.retries_429, "wait_429_seconds": round(budget.wait_429)}
    return out, summary


# ---------------------------------------------------------------------------
# K8 커뮤니티 요약(graphrag/indexer/index_graph.py 에서 옮김. 라벨과 LLM 호출만 바꿈)
# ---------------------------------------------------------------------------
def entity_key(label: str, props: dict) -> str:
    clean = {k: v for k, v in props.items() if k not in common.SYSTEM_PROPS}
    return label + "|" + json.dumps(clean, ensure_ascii=False, sort_keys=True, default=str)


def read_entity_graph(driver, generation: str) -> tuple[list[dict], list[tuple[int, int, str]]]:
    records, _, _ = driver.execute_query(
        f"MATCH (n:{common.ENTITY_LABEL} {{generation: $g}}) "
        "RETURN elementId(n) AS id, [l IN labels(n) WHERE NOT l STARTS WITH '__'][0] AS label, "
        "properties(n) AS props", g=generation)
    entities = [{"id": r["id"], "label": r["label"], "props": dict(r["props"])} for r in records]
    for entity in entities:
        entity["key"] = entity_key(entity["label"], entity["props"])
    entities.sort(key=lambda e: e["key"])
    position = {entity["id"]: number for number, entity in enumerate(entities)}
    records, _, _ = driver.execute_query(
        f"MATCH (a:{common.ENTITY_LABEL} {{generation: $g}})-[r]->(b:{common.ENTITY_LABEL} {{generation: $g}}) "
        "RETURN elementId(a) AS a, elementId(b) AS b, type(r) AS t", g=generation)
    relations = {(position[r["a"]], position[r["b"]], r["t"]) for r in records if r["a"] in position and r["b"] in position}
    return entities, sorted(relations)


def member_hash(entities: list[dict], members: list[int], relations: list) -> str:
    inside = set(members)
    inner = sorted(f"{entities[a]['key']}->{t}->{entities[b]['key']}" for a, b, t in relations if a in inside and b in inside)
    return common.sha256_text("\n".join([REPORT_VERSION] + [entities[i]["key"] for i in members] + inner))


def short_name(entity: dict) -> str:
    values = [str(v) for k, v in sorted(entity["props"].items()) if k not in common.SYSTEM_PROPS]
    return f"{entity['label']}({(values[0] if values else '')[:40]})"


def summarize_community(chat, budget, entities: list[dict], members: list[int], relations: list) -> dict:
    """묶음 하나를 글로 바꿔 LLM 에 보내고 보고서(title, summary, findings)를 받음. 형식이 틀리면 두 번까지 다시 물음."""
    from neo4j_graphrag.components.entity_relation_extractor import fix_invalid_json
    inside = set(members)
    degree = {i: 0 for i in members}
    for a, b, _ in relations:
        if a in inside and b in inside:
            degree[a] += 1
            degree[b] += 1
    shown = sorted(sorted(members, key=lambda i: (-degree[i], i))[:COMMUNITY_MAX_ENTITIES])
    refs = {f"e{k}": i for k, i in enumerate(shown, 1)}
    back = {i: ref for ref, i in refs.items()}
    lines = [f"e{k}. " + common.entity_description(entities[i]["label"], entities[i]["props"])[:300]
             for k, i in enumerate(shown, 1)]
    rels = [f"{back[a]} -[{t}]-> {back[b]}" for a, b, t in relations if a in back and b in back]
    prompt = REPORT_USER.format(entities="\n".join(lines), relations="\n".join(rels) or "(없음)")

    def plain(text) -> str:
        return re.sub(r"\s{2,}", " ", ENTITY_REF.sub("", str(text))).strip()

    for attempt in range(LLM_FORMAT_RETRIES + 1):
        try:
            data = json.loads(fix_invalid_json(core_onto.chat_once(
                chat, budget, [SystemMessage(content=REPORT_SYSTEM), HumanMessage(content=prompt)])))
            findings = []
            for finding in data.get("findings") or []:
                names = [short_name(entities[refs[r]]) for r in finding.get("entities") or [] if r in refs]
                findings.append(f"{plain(finding.get('text', ''))} [근거: {', '.join(names) or '없음'}]")
            if not data.get("title") or not data.get("summary"):
                raise ValueError("title 또는 summary가 비어 있음")
            return {"title": plain(data["title"]), "summary": plain(data["summary"]), "findings": findings,
                    "tries": attempt + 1}
        except (json.JSONDecodeError, ValueError, KeyError, TypeError, AttributeError) as error:
            if attempt == LLM_FORMAT_RETRIES:
                raise
            log(f"[K8 재시도 {attempt + 1}] 보고서 형식 오류: {type(error).__name__}")
    raise RuntimeError("도달하지 않음")


def k8_summarize(driver, generation: str, run_id: str, cache: dict, budget) -> tuple[dict, dict]:
    entities, relations = read_entity_graph(driver, generation)
    edges = sorted({(min(a, b), max(a, b)) for a, b, _ in relations if a != b})
    graph_name = "k8-onto-" + common.sha256_text(generation + "|" + run_id)[:12]
    groups = common.detect_communities(driver, graph_name, [e["id"] for e in entities], edges, COMMUNITY_SEED)
    hashes = [member_hash(entities, g, relations) for g in groups]
    targets = [(g, h) for g, h in zip(groups, hashes) if len(g) >= COMMUNITY_MIN_SIZE]
    todo = [(g, h) for g, h in targets if h not in cache]
    log(f"[K8] 엔티티 {len(entities)}개, 관계 {len(relations)}개 → 묶음 {len(groups)}개, "
        f"엔티티 {COMMUNITY_MIN_SIZE}개 이상 {len(targets)}개, 보고서 LLM {len(todo)}번, 재사용 {len(targets) - len(todo)}개")
    if budget.http + len(todo) > budget.limit:
        raise SystemExit(f"보고서 {len(todo)}건을 더하면 Groq 호출 상한 {budget.limit}번을 넘음(지금 {budget.http}번): 멈춤")
    reports = {h: dict(cache[h]) for _, h in targets if h in cache}
    http_before = budget.http
    if todo:
        chat = make_chat()
        with ThreadPoolExecutor(max_workers=LLM_CONCURRENCY) as pool:
            made = list(pool.map(lambda item: summarize_community(chat, budget, entities, item[0], relations), todo))
        for (_, h), report in zip(todo, made):
            reports[h] = report
    need_vector = [h for _, h in targets if "embedding" not in reports[h]]
    texts = [reports[h]["title"] + "\n" + reports[h]["summary"] + "\n" + "\n".join(reports[h]["findings"]) for h in need_vector]
    for h, vector in zip(need_vector, embed_texts(texts)):
        reports[h]["embedding"] = vector
    rows = common.build_community_rows(groups, hashes, entities, reports, COMMUNITY_MIN_SIZE)
    common.k8_write_communities(driver, generation, run_id, rows, EMBED_DIMENSION, COMMUNITY_INDEX)
    for row in rows[:3]:
        log(f"      보고서 예: 「{row['title']}」 (엔티티 {row['size']}개)")
    result = {"entities": len(entities), "relations": len(relations), "groups": len(groups), "summarized": len(targets),
              "llm_reports": len(todo), "reused": len(targets) - len(todo), "groq_http": budget.http - http_before,
              "format_retries": sum(reports[h].get("tries", 1) - 1 for _, h in todo)}
    return result, reports


def verify_communities(driver, generation: str) -> dict:
    records, _, _ = driver.execute_query(
        f"MATCH (c:{common.COMMUNITY_LABEL} {{generation: $g}}) OPTIONAL MATCH (e)-[:IN_COMMUNITY]->(c) "
        "WITH c, collect(e) AS ms RETURN count(c) AS communities, "
        "sum(CASE WHEN c.summary IS NULL OR c.summary = '' OR c.embedding IS NULL THEN 1 ELSE 0 END) AS incomplete, "
        "sum(CASE WHEN size(ms) = 0 THEN 1 ELSE 0 END) AS empty, "
        f"sum(size([m IN ms WHERE NOT m:{common.ENTITY_LABEL} OR m.generation <> $g])) AS foreign_members", g=generation)
    result = dict(records[0])
    result["ok"] = result["incomplete"] == 0 and result["empty"] == 0 and result["foreign_members"] == 0
    return result


# ---------------------------------------------------------------------------
# 검색엔진과 ④ 검증용 읽기
# ---------------------------------------------------------------------------
def read_old_vectors(os_client: OpenSearch, index: str | None) -> dict[str, list[float]]:
    if not index or not os_client.indices.exists(index=index):
        return {}
    old = {}
    for hit in helpers.scan(os_client, index=index, query={"_source": ["text_hash", "embedding"]}):
        old.setdefault(hit["_source"]["text_hash"], hit["_source"]["embedding"])
    return old


def index_mapping(tokenizer_meta: dict) -> dict:
    keyword_fields = {name: {"type": "keyword"} for name in META_FIELDS}
    return {
        "settings": {"index": {"knn": True, "number_of_shards": 1, "number_of_replicas": 0,
                               "similarity": {"bm25_lab": {"type": "BM25", "k1": BM25_K1, "b": BM25_B}}}},
        "mappings": {"_meta": {"tokenizer": tokenizer_meta}, "properties": {
            "chunk_id": {"type": "keyword"}, "doc_id": {"type": "keyword"}, "text_hash": {"type": "keyword"},
            "text": {"type": "text", "index": False},
            "text_tokens": {"type": "text", "analyzer": "whitespace", "similarity": "bm25_lab"},
            "embedding": {"type": "knn_vector", "dimension": EMBED_DIMENSION,
                          "method": {"name": "hnsw", "engine": "lucene", "space_type": "cosinesimil"}},
            **keyword_fields}}}


def search_chunk_ids(os_client: OpenSearch, index: str) -> set[str]:
    if not os_client.indices.exists(index=index):
        return set()
    return {h["_source"]["chunk_id"] for h in helpers.scan(os_client, index=index, query={"_source": ["chunk_id"]})}


def graph_counts(driver, generation: str) -> dict:
    """이 세대의 라벨별 노드 수, 관계 이름별 수, 청크 노드의 chunk_id 목록."""
    records, _, _ = driver.execute_query(
        f"MATCH (n:{common.ENTITY_LABEL} {{generation: $g}}) WITH [l IN labels(n) WHERE NOT l STARTS WITH '__'][0] AS label "
        "RETURN label, count(*) AS c ORDER BY label", g=generation)
    labels = {r["label"]: r["c"] for r in records}
    records, _, _ = driver.execute_query(
        "MATCH (a {generation: $g})-[r]->(b {generation: $g}) RETURN type(r) AS t, count(*) AS c ORDER BY t", g=generation)
    rels = {r["t"]: r["c"] for r in records}
    records, _, _ = driver.execute_query(
        f"MATCH (c:{common.CHUNK_LABEL} {{generation: $g}}) RETURN collect(c.chunk_id) AS ids", g=generation)
    return {"labels": labels, "relationships": rels, "chunk_ids": list(records[0]["ids"])}


# ---------------------------------------------------------------------------
# 단계별 요약(화면과 기록용)
# ---------------------------------------------------------------------------
def count_by(items, key) -> dict:
    out: dict = {}
    for item in items:
        k = key(item)
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))


def fill_rates(onto, results: list[dict]) -> dict:
    """채움 비율: 남은 노드마다, LLM 추출이 아닌 값 속성(메타데이터, 규칙 식, 맞추기 표)이 채워졌는지를 클래스.속성별로 셈."""
    rates: dict[str, list[int]] = {}
    for result in results:
        shapes = {s["label"]: s for s in onto.shapes(result["doc"])}
        for node in result["nodes"]:
            if ":ref:" in node["id"] or node["label"] not in shapes:
                continue  # 키만 있는 참조 노드는 셈에서 뺌
            for p in shapes[node["label"]]["props"]:
                if p["kind"] == "value" and p["fill"] != core_onto.LLM_FILL:
                    cell = rates.setdefault(f"{result['doc']}:{node['label']}.{p['name']}", [0, 0])
                    cell[0] += 1 if core_onto.present(node["properties"].get(p["name"])) else 0
                    cell[1] += 1
    return {k: f"{a}/{b}" for k, (a, b) in sorted(rates.items())}


# ---------------------------------------------------------------------------
# 전체 흐름
# ---------------------------------------------------------------------------
def run(args) -> None:
    until = stage_view.parse_until(args.until)
    kg_track = until is None or until["track"] == "kg"
    search_track = until is None or until["track"] == "search"
    started = time.time()
    driver = neo4j_driver()
    os_client = opensearch_client()
    gds_ok = check_environment(driver, os_client, want_communities=not args.skip_communities)
    communities = gds_ok and not args.skip_communities
    log(f"코드: {'교육생 my_onto.py(--mine)' if args.mine else '강사 core_onto.py'}")

    onto = core_onto.Ontology(TTL_DIR, SCHEMA_DIR)
    log(f"온톨로지: 문서 종류 {onto.docs()}, 승인본 버전 {onto.approval.get('ontology', {}).get('version')}, "
        f"믿지 말 것(그래프에 넣지 않음) {onto.distrusted_names()}")
    log(f"      맞추기 표(승인된 줄만): " + ", ".join(f"{k.split('#')[-1]} {len(v['pairs'])}줄" for k, v in onto.tables.items())
        + f", 승인 안 된 줄 {sum(onto.table_rows_skipped.values())}줄 뺌")

    # ② 공통 단계(앞부분)
    rows = read_chroma_rows()
    chunks = common.prepare_chunks(rows)
    log(f"② 공통 단계: Chroma {COLLECTION_NAME}에서 {len(rows)}개 읽음(다루지 않는 청크 {sorted(EXCLUDED_CHUNKS)} 뺌). "
        f"문서 유형별 {count_by(chunks, lambda c: c['doc_type'])}")
    units = core_onto.make_units(chunks, onto)
    if args.sample:
        units = pick_sample(units, args.sample)
        keep = {u["chunk_id"] for u in units}
        chunks = [c for c in chunks if c["chunk_id"] in keep]
        log(f"      표본 실행: 문서 종류마다 본문 추출 청크 {args.sample}개 → 추출 청크 {len(units)}개, 청크 {len(chunks)}개")
    input_sha256 = common.sha256_text(json.dumps([c["chunk_id"] for c in chunks] + [u["unit_id"] for u in units]))

    # ① 세대 ID
    active = read_active()
    signature = config_signature(onto)
    issued = common.issue_generation(args.run, active, input_sha256, signature, args.full_reindex or bool(args.sample),
                                     GENERATION_TAG)
    generation = issued["generation"]
    if issued["skip"] and until is None:
        log(f"① 세대 ID {generation} → 사전 검사: 입력과 설정이 활성 세대와 같아 할 일 없음(그래도 만들려면 --full-reindex)")
        return
    if active and generation == active["generation"]:
        raise SystemExit(f"세대 {generation}는 지금 활성 세대임: 새 실행 이름(--run)으로 해야 함")
    log(f"① 세대 ID {generation}" + (f" (--until {until['step'].lower()}: {stage_view.TRACK_NAME[until['track']]}만)" if until else ""))
    clean_leftovers(driver, os_client, generation, kg=kg_track, search=search_track)
    run_id = f"{args.run}@{time.strftime('%Y%m%d%H%M%S')}"
    gen_dir = GENERATIONS_DIR / generation
    stage = stage_view.StageReporter(until, gen_dir, BASE_DIR, log)
    save_json(gen_dir / "prepared-chunks.json", chunks)
    report = {"run_id": run_id, "generation": generation, "code": "my_onto" if args.mine else "core_onto",
              "sample": args.sample, "chunks": len(chunks), "excluded_chunks": sorted(EXCLUDED_CHUNKS)}
    budget = core_onto.CallBudget(GROQ_CALL_LIMIT)

    previous_dir = Path(args.reuse) if args.reuse else (GENERATIONS_DIR / active["generation"] if active else None)
    previous_llm = load_json(previous_dir / "llm_raw.json") if previous_dir and (previous_dir / "llm_raw.json").exists() else None
    previous_reports = (load_json(previous_dir / "community_reports.json")
                        if previous_dir and (previous_dir / "community_reports.json").exists() else {})
    if previous_dir:
        log(f"      앞 결과 폴더: {previous_dir} (LLM 응답 {len((previous_llm or {}).get('units', []))}건, "
            f"보고서 {len(previous_reports)}개)")

    if kg_track:
        # --- O1 스키마(핵심 1단계)
        schemas = {doc: steps.build_doc_schema(onto, doc) for doc in onto.docs()}
        for doc, schema in schemas.items():
            GraphSchema.model_validate(json.loads(json.dumps(schema)))  # 라이브러리가 받는 꼴인지 확인(검증이 사본을 바꾸므로 사본으로)
        report["o1"] = {doc: {"node_types": len(s["node_types"]), "relationship_types": len(s["relationship_types"]),
                              "patterns": len(s["patterns"]), "constraints": count_by(s["constraints"], lambda c: c["type"]),
                              "llm_extraction": onto.llm_extraction(doc)} for doc, s in schemas.items()}
        log(f"[O1] 스키마: " + "; ".join(f"{d} 노드 {v['node_types']}, 관계 {v['relationship_types']}, 제약 {v['constraints']}"
                                       for d, v in report["o1"].items()))
        if stage.done("O1", lambda: {"lines": [f"{d}: 라벨 {[n['label'] for n in s['node_types']]}, 패턴 {len(s['patterns'])}개, "
                                               f"제약 {[(c['type'], c['node_type'], c['property_names'][0]) for c in s['constraints']]}"
                                               for d, s in schemas.items()], "data": schemas}):
            return driver.close()

        # --- K1 추출 청크
        report["k1"] = {"units": len(units), "by_doc_kind": count_by(units, lambda u: f"{u['doc']}:{u['kind']}"),
                        "body_units": sum(u["body"] for u in units)}
        log(f"[K1] 추출 청크 {len(units)}개, 본문 {report['k1']['body_units']}개. 종류별 {report['k1']['by_doc_kind']}")
        if stage.done("K1", lambda: {"lines": [f"{u['unit_id']} {u['kind']} 본문={u['body']} 키={u['item_key']} "
                                               f"「{short(u['text'], 50)}」" for u in units[:: max(1, len(units) // 12)]],
                                     "data": [{k: v for k, v in u.items() if k != "meta"} for u in units]}):
            return driver.close()

        # --- K2 LLM 추출
        try:
            raw, report["k2"] = k2_extract(units, onto, schemas, previous_llm, budget)
        except core_onto.BudgetExceeded as error:
            raise SystemExit(f"[K2] {error}")
        save_json(gen_dir / "llm_raw.json", {"units": list(raw.values()), "summary": report["k2"]})
        log(f"[K2] 보냄 {report['k2']['sent']}건, 재사용 {report['k2']['reused']}건, 실패 {report['k2']['failed']}건, "
            f"형식 오류로 다시 부름 {report['k2']['format_retries']}번, Groq 호출 {report['k2']['groq_http']}번, "
            f"429 대기 {report['k2']['retries_429']}번")
        if stage.done("K2", lambda: {"lines": [f"{r['unit_id']}: " + (short(r.get('content', r.get('error')), 100))
                                               for r in list(raw.values())[:8]], "data": report["k2"]}):
            return driver.close()

        # --- O2 채우기, O3 걸러내기(핵심 2, 3단계)
        stop_after_fill = until is not None and until["step"] == "O2"
        results = []
        for unit in units:
            content = raw.get(unit["unit_id"], {}).get("content")
            if stop_after_fill:  # 채우기까지만 보여 줌
                graph = core_onto.parse_raw_graph(content, unit["unit_id"]) if content else {"nodes": [], "relationships": []}
                filled = steps.fill_unit(onto, unit["doc"], unit, graph) if unit["body"] else graph
                results.append({"unit_id": unit["unit_id"], "doc": unit["doc"], **filled})
            else:
                results.append(core_onto.process_unit(steps, onto, unit["doc"], unit, schemas[unit["doc"]], content))
        if stage.done("O2", lambda: {"lines": [f"{r['unit_id']}: " + "; ".join(node_line(n) for n in r["nodes"][:3])
                                               for r in results if r["nodes"]][:10], "data": results}):
            return driver.close()
        pruned_nodes: dict = {}
        for r in results:
            for k, v in (r.get("pruned") or {}).get("nodes", {}).items():
                pruned_nodes[k] = pruned_nodes.get(k, 0) + v
        report["o2_o3"] = {"status": count_by(results, lambda r: f"{r['doc']}:{r['status']}"),
                           "raw_nodes": sum(r.get("raw", {}).get("nodes", 0) for r in results),
                           "filled_nodes": sum(r.get("filled", {}).get("nodes", 0) for r in results),
                           "kept_nodes": sum(len(r["nodes"]) for r in results),
                           "kept_relationships": sum(len(r["relationships"]) for r in results),
                           "pruned_nodes": pruned_nodes, "fill_rates": fill_rates(onto, results)}
        save_json(gen_dir / "unit_results.json", results)
        o = report["o2_o3"]
        log(f"[O2] 채우기: LLM 노드 {o['raw_nodes']}개 → 채운 뒤 {o['filled_nodes']}개. 상태 {o['status']}")
        log(f"[O3] 걸러내기: 남은 노드 {o['kept_nodes']}개, 관계 {o['kept_relationships']}개, 지운 노드 {pruned_nodes}")
        not_full = {k: v for k, v in o["fill_rates"].items() if v.split("/")[0] != v.split("/")[1]}
        log(f"      채움 비율이 100%가 아닌 속성: {not_full or '없음'} (전체 {len(o['fill_rates'])}개)")
        if stage.done("O3", lambda: {"lines": [f"지운 노드(라벨:이유) {pruned_nodes}", f"채움 비율 {o['fill_rates']}"],
                                     "data": report["o2_o3"]}):
            return driver.close()

        # --- O4 합치기(핵심 4단계)
        merged_by_doc = {doc: core_onto.merge_doc(steps, onto, doc, [r for r in results if r["doc"] == doc])
                         for doc in onto.docs()}
        merged = core_onto.merge_all(merged_by_doc)
        report["o4"] = {"by_doc": {d: {"nodes": len(m["nodes"]), "relationships": len(m["relationships"]),
                                       "merged_groups": sum(1 for n in m["nodes"] if n["seen"] > 1),
                                       "conflicts": m["conflicts"]} for d, m in merged_by_doc.items()},
                        "nodes": len(merged["nodes"]), "relationships": len(merged["relationships"]),
                        "labels": count_by(merged["nodes"], lambda n: n["label"]),
                        "relationship_types": count_by(merged["relationships"], lambda r: r["type"]),
                        "key_only_nodes": sum(n["ref_only"] for n in merged["nodes"]),
                        "cross_doc_nodes": sum(len(n["doc_types"]) > 1 for n in merged["nodes"])}
        save_json(gen_dir / "merged_graph.json", merged)
        log(f"[O4] 합치기: 노드 {report['o4']['nodes']}개, 관계 {report['o4']['relationships']}개, "
            f"문서 종류를 넘어 합친 노드 {report['o4']['cross_doc_nodes']}개, 키만 있는 노드 {report['o4']['key_only_nodes']}개")
        log(f"      라벨별 {report['o4']['labels']}")
        if stage.done("O4", lambda: {"lines": [f"{d}: {v}" for d, v in report["o4"]["by_doc"].items()]
                                     + [node_line(n) for n in merged["nodes"] if len(n["units"]) > 2][:6], "data": merged}):
            return driver.close()

        # --- O5 검사(핵심 5단계)
        report["o5"] = {doc: steps.check_doc(onto, doc, merged_by_doc[doc]) for doc in onto.docs()}
        total = sum(v["violations"] for v in report["o5"].values())
        log(f"[O5] 검사: 위반 {total}건 " + str({d: v["violations"] for d, v in report["o5"].items()})
            + f", 키만 있는 노드에 걸려 뺀 위반 {sum(v['key_only_violations'] for v in report['o5'].values())}건")
        for doc, v in report["o5"].items():
            for rule, n in v["by_rule"].items():
                log(f"      {doc} {rule}: {n}건 ({v['messages'][rule]})")
        if stage.done("O5", lambda: {"lines": [f"{d}: 위반 {v['violations']} {v['by_rule']}" for d, v in report["o5"].items()],
                                     "data": report["o5"]}):
            return driver.close()

        # --- K4 적재
        nodes = [{"key": n["key"], "label": n["label"], "chunk_ids": n["chunk_ids"],
                  "props": {**n["props"], "units": n["units"], "doc_types": n["doc_types"]}} for n in merged["nodes"]]
        written = common.write_graph(driver, generation, run_id, chunks, nodes, merged["relationships"])
        report["k4"] = {"nodes": len(nodes), "chunk_nodes": len(chunks), "relationships": written}
        log(f"[K4] 적재: 엔티티 {len(nodes)}개, 청크 노드 {len(chunks)}개, 관계 {written}")
        if stage.done("K4", lambda: {"lines": [f"관계 {written}"], "data": report["k4"]}):
            return driver.close()

        # --- K6 설명 임베딩
        report["k6_embedded"] = common.k6_embed_descriptions(driver, generation, embed_texts, EMBED_DIMENSION, ENTITY_INDEX)
        log(f"[K6] 엔티티 설명 임베딩 {report['k6_embedded']}개, 벡터 인덱스 {ENTITY_INDEX}")
        if stage.done("K6", lambda: {"lines": [f"임베딩 {report['k6_embedded']}개"], "data": {"embedded": report["k6_embedded"]}}):
            return driver.close()

        # --- K8 커뮤니티 요약
        report["k8"] = None
        if communities:
            try:
                report["k8"], reports = k8_summarize(driver, generation, run_id, previous_reports, budget)
            except core_onto.BudgetExceeded as error:
                raise SystemExit(f"[K8] {error}")
            save_json(gen_dir / "community_reports.json", reports)
            if stage.done("K8", lambda: {"lines": [str(report["k8"])], "data": report["k8"]}):
                return driver.close()

    if search_track:
        index = index_name(generation)
        reuse_ok = bool(active) and active.get("embedding_model") == EMBEDDING_MODEL and active.get("embed_dimension") == EMBED_DIMENSION
        old_vectors = read_old_vectors(os_client, active["search_index"]) if reuse_ok else {}
        texts = [c["text"] for c in chunks]
        hashes = [c["text_hash"] for c in chunks]
        vectors, new_count = common.embed_with_reuse(texts, hashes, old_vectors, embed_texts)
        log(f"[S1] 임베딩 {new_count}개 새로, {len(chunks) - new_count}개 재사용")
        if stage.done("S1", lambda: {"lines": [f"새로 {new_count}, 재사용 {len(chunks) - new_count}"], "data": {"new": new_count}}):
            return driver.close()
        tokenizer = kr_tokenizer.tokenizer_from_chunks(chunks, kr_tokenizer.load_approved_aliases(ALIASES_APPROVED_PATH))
        docs = common.build_search_docs(chunks, hashes, vectors, tokenizer, META_FIELDS)
        log(f"[S2] 키워드 분석 {len(docs)}개. 예: {docs[0]['text_tokens'][:80]}")
        if stage.done("S2", lambda: {"lines": [d["text_tokens"][:100] for d in docs[:5]],
                                     "data": [{k: v for k, v in d.items() if k != "embedding"} for d in docs[:20]]}):
            return driver.close()
        report["s3"] = common.apply_search(os_client, index, docs, index_mapping(tokenizer.meta()))
        report["s1_new_embeddings"] = new_count
        log(f"[S3] 적재: 인덱스 {index}, 문서 {report['s3']['documents']}개, {report['s3']['indexed']}건 넣음")
        if stage.done("S3", lambda: {"lines": [str(report["s3"])], "data": report["s3"]}):
            return driver.close()

    # --- ④ 검증
    all_ids = {c["chunk_id"] for c in chunks}
    counts = graph_counts(driver, generation)
    verify = common.verify_chunk_ids(all_ids, search_chunk_ids(os_client, index), counts["chunk_ids"])
    report["verify"] = {k: v for k, v in verify.items()}
    report["verify"]["shacl_violations"] = sum(v["violations"] for v in report["o5"].values())
    log(f"④ 검증: {'통과' if verify['ok'] else '실패'} (검색엔진과 그래프의 청크 ID 비교, 청크 {len(all_ids)}개). "
        f"검사 위반 {report['verify']['shacl_violations']}건(기록만 함)")
    if communities:
        c = report["verify"]["communities"] = verify_communities(driver, generation)
        verify["ok"] = verify["ok"] and c["ok"]
        log(f"④ 검증(K8): {'통과' if c['ok'] else '실패'} {c}")
    report["neo4j"] = {"labels": counts["labels"], "relationships": counts["relationships"]}
    report["groq_http_total"] = budget.http
    report["elapsed_seconds"] = round(time.time() - started)
    save_json(gen_dir / "build_report.json", report)
    log(f"      Neo4j 라벨별 {counts['labels']}")
    log(f"      Neo4j 관계별 {counts['relationships']}")
    if not verify["ok"]:
        raise SystemExit(f"④ 검증 실패: 게시하지 않음. 자세한 목록: {gen_dir / 'build_report.json'}")

    # --- ⑤ 게시(표본 실행은 게시하지 않음)
    if args.sample:
        log(f"⑤ 게시 안 함(표본 실행). 완료: {report['elapsed_seconds']}초, Groq 호출 {budget.http}번")
    else:
        common.publish_active({"generation": generation, "search_index": index, "neo4j_generation": generation,
                               "entity_label": common.ENTITY_LABEL, "chunk_label": common.CHUNK_LABEL,
                               "community_label": common.COMMUNITY_LABEL, "entity_index": ENTITY_INDEX,
                               "community_index": COMMUNITY_INDEX, "chunk_count": len(chunks),
                               "input_sha256": input_sha256, "config_signature": signature,
                               "embedding_model": EMBEDDING_MODEL, "embed_dimension": EMBED_DIMENSION,
                               "published_at": time.strftime("%Y-%m-%d %H:%M:%S"), "runs": [run_id]}, ACTIVE_FILE)
        log(f"⑤ 게시: 활성 세대 파일 → {generation}. 완료: {report['elapsed_seconds']}초, Groq 호출 {budget.http}번")
    log(f"다음: ../.venv/Scripts/python.exe check_onto.py --generation {generation}")
    driver.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="온톨로지 인덱싱 예제(전체 재색인)")
    parser.add_argument("--run", required=True, help="실행 이름(예: hong-f1). 같은 이름이면 같은 세대 ID")
    parser.add_argument("--sample", type=int, default=0, help="표본 실행: 문서 종류마다 본문 추출 청크를 이 수만큼(게시하지 않음)")
    parser.add_argument("--full-reindex", action="store_true", help="사전 검사를 건너뛰고 새 세대를 만듦")
    parser.add_argument("--skip-communities", action="store_true", help="K8 커뮤니티 요약을 건너뜀")
    parser.add_argument("--until", default=None, metavar="단계",
                        help="이 단계에서 멈춰 결과를 보여 줌. KG: o1, k1, k2, o2, o3, o4, o5, k4, k6, k8. 검색엔진: s1, s2, s3")
    parser.add_argument("--reuse", default=None, help="앞 세대 폴더(llm_raw.json, community_reports.json)")
    parser.add_argument("--mine", action="store_true", help="강사 코드 대신 교육생 코드(my_onto.py)로 실행함")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
