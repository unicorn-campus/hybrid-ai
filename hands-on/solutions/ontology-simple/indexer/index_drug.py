"""안전상비의약품 온톨로지 인덱서. e약은요 13건을 읽어 Neo4j 그래프로 만듦.

실행(ontology-simple 폴더에서):
  ../ontology/.venv/Scripts/python.exe indexer/index_drug.py                전체(적재까지)
  ../ontology/.venv/Scripts/python.exe indexer/index_drug.py --until split  나누기까지 하고 멈춤(적재 안 함)
  ../ontology/.venv/Scripts/python.exe indexer/index_drug.py --sample 3     LLM 추출을 3청크만(적재 안 함)

위에서 아래로 읽으면 단계 7개가 차례로 나옴. 단계 함수는 입력을 받아 결과를 돌려주기만 하고, 순서는 main 이 정함.
"""
import argparse
import asyncio
import copy
import hashlib
import json
import logging
import re
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote, unquote

import groq
import neo4j
import pyshacl
from dotenv import dotenv_values
from langchain_cohere import CohereEmbeddings
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from neo4j_graphrag.components.entity_relation_extractor import LLMEntityRelationExtractor, OnError, fix_invalid_json
from neo4j_graphrag.components.graph_pruning import GraphPruning
from neo4j_graphrag.components.schema import GraphSchema
from neo4j_graphrag.components.types import Neo4jGraph, TextChunk, TextChunks
from neo4j_graphrag.indexes import create_vector_index
from neo4j_graphrag.llm import LLMInterface, LLMResponse
from rdflib import RDF, Graph, Literal, URIRef
from rdflib.namespace import SH

import onto as ot

logging.getLogger("neo4j_graphrag").setLevel(logging.ERROR)  # 노드가 없는 청크마다 나오는 가지치기 경고를 숨김

HERE = Path(__file__).resolve().parent
BASE = HERE.parent                      # ontology-simple/
REPO = HERE.parents[3]                  # hybrid-ai/
DATA = HERE / "data"
SECRETS = REPO / "secrets" / ".env"                           # GROQ_API_KEY, COHERE_API_KEY
NEO4J_ENV = REPO / "backing-services" / "neo4j" / ".env"      # NEO4J_PASSWORD
NEO4J_URI = "bolt://localhost:7687"

LLM_MODEL, LLM_MAX_TOKENS, LLM_TIMEOUT = "openai/gpt-oss-120b", 16000, 180
GROQ_CALL_LIMIT = 60                    # 전체 실행에서 Groq 에 보내는 호출 수 상한
EMBED_MODEL, EMBED_DIM = "embed-v5.0-fast", 2048
VECTOR_INDEX = "drug_chunk_embedding"
ENTITY_MARK = "__DrugEntity__"          # 이 예제가 만든 추출 노드의 표시 라벨(지울 때 이것만 지움)
EXAMPLE = "196800036-S5"                # 화면에 예로 보여 줄 청크(판콜에이내복액 S5)
STAGES = ["read", "split", "extract", "fill", "merge", "check"]


def say(text: str) -> None:
    print(text, flush=True)


def secret(name: str, path: Path = SECRETS) -> str:
    value = (dotenv_values(path).get(name) or "").strip()
    if not value:
        raise SystemExit(f"{path} 에 {name}=... 줄이 필요함")
    return value


# ===========================================================================
# 1단계. 온톨로지 읽기
# ===========================================================================
def read_ontology() -> dict:
    """1단계. 온톨로지 읽기: Turtle 을 읽어 클래스, Shape, LLM 지시(GraphSchema), 매핑표를 준비함.

    교재 개념: 개념(클래스와 관계), 분류(코드 목록, 매핑표), Define 과 Extract 지시.
    """
    onto = ot.load_ontology(BASE / "ttl")
    classes, shapes = ot.read_classes(onto), ot.read_shapes(onto)
    schema = ot.build_extract_schema(onto, classes, shapes)
    rules = json.loads((BASE / "schema/doc/drug_guide/unit_text_rules.json").read_text(encoding="utf-8"))
    tables = {str(p["table"]): len(ot.approved_rows(onto, p["table"]))
              for s in shapes.values() for p in s["props"] if p["table"]}
    say(f"[1단계 읽기] 클래스 {len(classes)}, Shape {len(shapes)}, LLM 추출 클래스 {len(schema['node_types'])}, "
        f"가지치기 제약 {len(schema['constraints'])}, 매핑표 approved 행 {tables}")
    t = schema["node_types"][0]
    say(f"  예) {t['label']}.{t['properties'][0]['name']} 에 LLM 이 읽는 지시: {t['properties'][0]['description'][:60]}...")
    return {"onto": onto, "classes": classes, "shapes": shapes, "schema": schema, "rules": rules,
            "summary": {"classes": len(classes), "llm_classes": len(schema["node_types"]), "approved_rows": tables}}


# ===========================================================================
# 2단계. 문서 나누기
# ===========================================================================
def split_documents(rules: dict) -> list[dict]:
    """2단계. 문서 나누기: 문서마다 머리말에서 메타데이터를 읽고 '## 질문' 절 하나를 청크 하나로 나눔.

    교재 개념: 청킹(절 경계로 나눔). 절 제목이 규칙의 일곱 가지 밖이면 원본이 바뀐 것이라 멈춤.
    """
    chunks = []
    for path in sorted((BASE / "docs/drug_guides").glob("*.md")):
        head, *sections = re.split(rules["marker_regex"], path.read_text(encoding="utf-8"), flags=re.M)
        meta = {k: re.search(rx, head, re.M).group(1) for k, rx in rules["metadata_regex"].items() if k != "guide_updated"}
        source = re.search(r"\((https?://[^)\s]+)\)", head).group(1)
        for i in range(0, len(sections), 2):
            title, body = sections[i].strip(), sections[i + 1].strip()
            if title not in rules["section_codes"]:
                raise SystemExit(f"{path.name}: 절 제목이 규칙 밖임(원본이 바뀜): {title}")
            code = rules["section_codes"][title]
            chunks.append({"chunk_id": f"{meta['item_seq']}-{code}", "item_seq": meta["item_seq"], "doc_title": meta["doc_title"],
                           "section": code, "section_title": title, "source": source, "text": body})
    docs, llm = {c["item_seq"] for c in chunks}, [c for c in chunks if c["section"] in rules["llm_sections"]]
    expected = rules["counts"]
    if (len(docs), len(chunks), len(llm)) != (expected["documents"], expected["units_body"], expected["llm_units"]):
        raise SystemExit(f"건수가 규칙과 다름: 문서 {len(docs)}, 청크 {len(chunks)}, LLM 대상 {len(llm)}")
    say(f"[2단계 나누기] 문서 {len(docs)}, 본문 청크 {len(chunks)}, LLM 추출 대상 {len(llm)} (규칙의 건수와 같음)")
    ex = next(c for c in chunks if c["chunk_id"] == EXAMPLE)
    say(f"  예) {ex['chunk_id']} ({ex['doc_title']}, {ex['section_title'][:20]}...): {ex['text'][:50]}...")
    return chunks


# ===========================================================================
# 3단계. LLM 추출
# ===========================================================================
class ExtractLLM(LLMInterface):
    """neo4j-graphrag 추출기가 부르는 LLM. Groq 호출 수를 세고, 429 는 기다렸다 다시 부르며, 응답 원문을 남김."""

    def __init__(self, chat: ChatGroq) -> None:
        super().__init__(model_name=chat.model_name)
        self.chat, self.calls, self.last = chat, 0, ""

    def invoke(self, input, message_history=None, system_instruction=None):
        messages = ([SystemMessage(content=system_instruction)] if system_instruction else []) + [HumanMessage(content=input)]
        for attempt in range(3):
            if self.calls >= GROQ_CALL_LIMIT:
                raise SystemExit(f"Groq 호출 {GROQ_CALL_LIMIT}번 상한에 닿아 멈춤")
            self.calls += 1
            try:
                content = self.chat.invoke(messages).content
                break
            except groq.RateLimitError:  # 한도 초과: 잠깐 기다렸다 다시(호출 수에 셈)
                if attempt == 2:
                    raise
                time.sleep(20)
        self.last = drop_empty_props(content)
        return LLMResponse(content=self.last)

    async def ainvoke(self, input, message_history=None, system_instruction=None):
        return await asyncio.to_thread(self.invoke, input, message_history, system_instruction)


def drop_empty_props(content: str) -> str:
    """응답에서 값이 빈 속성(null, 빈 글)을 뺌. JSON 으로 못 읽으면 원문 그대로."""
    try:
        data = json.loads(fix_invalid_json(content))
        for node in data.get("nodes", []):
            node["properties"] = {k: v for k, v in (node.get("properties") or {}).items() if v not in (None, "", [])}
        return json.dumps(data, ensure_ascii=False)
    except Exception:
        return content


def extract_entities(chunks: list[dict], schema: dict, llm_sections: list[str], use_cache: bool, sample: int | None) -> dict:
    """3단계. LLM 추출: 금지 절(S3, S4, S5) 청크마다 LLM 에게 낱말 노드를 뽑게 하고 스키마 밖 노드를 가지치기함.

    교재 개념: Extract(온톨로지 지시로 뽑기). 응답은 청크 본문과 스키마의 SHA-256 을 키로 캐시해 다시 돌릴 때 LLM 을 부르지 않음.
    반환값: {"nodes": {chunk_id: [{label, properties}]}, "calls": LLM 호출 수, "cache_hits": 캐시 사용 수, "pruned": 지운 노드 수}
    """
    cache_file = DATA / "llm_cache.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    targets = [c for c in chunks if c["section"] in llm_sections]
    empty = [c["chunk_id"] for c in targets if not c["text"].strip()]  # e약은요에 답이 없는 절. 뽑을 글이 없어 LLM 을 부르지 않음
    targets = [c for c in targets if c["text"].strip()]
    if sample:  # 예시 청크를 맨 앞에 두고 N 개만
        targets = sorted(targets, key=lambda c: c["chunk_id"] != EXAMPLE)[:sample]
    llm = ExtractLLM(ChatGroq(model=LLM_MODEL, api_key=secret("GROQ_API_KEY"), temperature=0, max_tokens=LLM_MAX_TOKENS,
                              timeout=LLM_TIMEOUT, max_retries=0))
    extractor = LLMEntityRelationExtractor(llm=llm, create_lexical_graph=False, on_error=OnError.RAISE)
    graph_schema = GraphSchema.model_validate(copy.deepcopy(schema))
    nodes, hits, pruned = {}, 0, Counter()
    for chunk in targets:
        key = hashlib.sha256((chunk["text"] + json.dumps(schema, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
        if use_cache and key in cache:
            content, hits = cache[key], hits + 1
        else:
            for attempt in range(3):  # 형식 오류는 같은 입력으로 두 번까지 다시 부름
                try:
                    chunk_in = TextChunks(chunks=[TextChunk(text=chunk["text"], index=0, uid=chunk["chunk_id"])])
                    asyncio.run(extractor.run(chunks=chunk_in, schema=graph_schema, examples=""))
                    break
                except SystemExit:
                    raise
                except Exception as error:
                    say(f"    [추출 재시도 {attempt + 1}] {chunk['chunk_id']}: {type(error).__name__}: {str(error)[:80]}")
                    if attempt == 2:
                        raise SystemExit(f"추출 실패: {chunk['chunk_id']}: {type(error).__name__}: {str(error)[:160]}")
            content = llm.last
            cache[key] = content
            DATA.mkdir(exist_ok=True)
            cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
        result = asyncio.run(GraphPruning().run(graph=Neo4jGraph.model_validate(json.loads(fix_invalid_json(content))),
                                                schema=GraphSchema.model_validate(copy.deepcopy(schema))))
        pruned.update(p.label for p in result.pruning_stats.pruned_nodes)
        nodes[chunk["chunk_id"]] = [{"label": n.label, "properties": dict(n.properties or {})} for n in result.graph.nodes]
    counts = Counter(n["label"] for ns in nodes.values() for n in ns)
    say(f"[3단계 추출] 청크 {len(targets)}개(빈 절 {len(empty)}개는 건너뜀), LLM 호출 {llm.calls}번, 캐시 사용 {hits}번, "
        f"노드 {dict(counts)}, 가지치기로 지움 {dict(pruned)}")
    if EXAMPLE in nodes:
        say(f"  예) {EXAMPLE}: " + ", ".join(f"{n['label']}='{list(n['properties'].values())[0]}'" for n in nodes[EXAMPLE]))
    return {"nodes": nodes, "calls": llm.calls, "cache_hits": hits, "pruned": dict(pruned), "targets": targets, "skipped_empty": empty}


# ===========================================================================
# 4단계. 채우기
# ===========================================================================
def fill_graph(onto: ot.Onto, classes: dict, shapes: dict, extracted: dict) -> dict:
    """4단계. 채우기: LLM 이 만들지 않는 노드, 속성, 관계를 Shape 의 drug:fill 대로 만듦.

    교재 개념: 분류 규칙. 코드 목록(효능군 노드), 메타데이터(품목 노드, AVOID_WITH, NOT_FOR), 매핑표(IN_GROUP, REFERS_TO_GROUP, mentions_ingredient).
    이 단계의 품목 노드는 청크마다 하나라 중복이 있음. 합치는 일은 5단계가 함.
    """
    nodes, rels = [], []
    for label, c in classes.items():  # ① 코드 목록으로 노드를 만듦
        for code in (ot.code_list(onto, c["code_list"]) if c["code_list"] else []):
            nodes.append({"id": f"{label}:{code}", "label": label, "props": {c["key"]: code}, "from_chunk": None})
    tables = {}
    for chunk in extracted["targets"]:
        made = {}  # 이 청크에서 만든 노드: 라벨 -> 노드 목록
        for label, shape in shapes.items():
            if shape["key_fill"] == "메타데이터":  # ② 키를 메타데이터로 채우는 클래스는 청크 메타데이터로 노드를 만듦
                props = {p["name"]: chunk[p["name"]] for p in shape["props"] if p["kind"] == "value" and p["fill"] == "메타데이터"}
                made.setdefault(label, []).append({"id": f"{chunk['chunk_id']}:{label}", "label": label, "props": props, "from_chunk": None})
        for i, n in enumerate(extracted["nodes"][chunk["chunk_id"]]):  # LLM 이 뽑은 노드
            made.setdefault(n["label"], []).append({"id": f"{chunk['chunk_id']}:{n['label']}:{i}", "label": n["label"],
                                                    "props": dict(n["properties"]), "from_chunk": chunk["chunk_id"]})
        for label, shape in shapes.items():  # ③ 속성과 관계를 채움
            for owner in made.get(label, []):
                for p in shape["props"]:
                    if p["fill"] == "메타데이터" and p["kind"] == "link":  # 같은 청크에서 뽑힌 노드에 이음
                        rels += [(owner["id"], p["name"], t["id"]) for t in made.get(p["target"], [])]
                    elif p["fill"] in ("매핑표", "코드 목록") and p["table"]:  # 매핑표의 행이나 코드 목록의 이름으로 찾음
                        rows = tables.setdefault(p["table"], ot.lookup_rows(onto, p["table"]))
                        word = owner["props"][classes[label]["key"]]
                        pairs = ot.find_words(word, rows) if p["longest_first"] else [r for r in rows if r[0] == word]
                        if p["kind"] == "link":
                            rels += [(owner["id"], p["name"], f"{p['target']}:{to}") for _, to in pairs]
                        elif pairs:
                            owner["props"][p["name"]] = pairs[0][1] if len(pairs) == 1 else [to for _, to in pairs]
        nodes += [n for ns in made.values() for n in ns]
    count = Counter(n["label"] for n in nodes), Counter(r[1] for r in rels)
    say(f"[4단계 채우기] 노드 {dict(count[0])}, 관계 {dict(count[1])}")
    for n in nodes:
        if n["from_chunk"] == EXAMPLE and n["label"] == "AvoidTarget":
            groups = [r[2].split(":")[1] for r in rels if r[0] == n["id"] and r[1] == "REFERS_TO_GROUP"]
            say(f"  예) {EXAMPLE}: '{n['props']['target_name']}' -> mentions_ingredient={n['props'].get('mentions_ingredient')}, REFERS_TO_GROUP={groups}")
    return {"nodes": nodes, "rels": rels}


# ===========================================================================
# 5단계. 합치기
# ===========================================================================
def merge_graph(onto: ot.Onto, classes: dict, filled: dict) -> dict:
    """5단계. 합치기: 키를 대표 이름 단계(drug:nameSteps)로 고른 뒤 키가 같은 노드를 하나로 합침.

    교재 개념: 동일 규칙(key, nameSteps). 합친 노드는 나온 청크를 모두 기억해 두었다가 적재에서 FROM_CHUNK 로 이음.
    """
    merged, final_id = {}, {}
    for n in filled["nodes"]:
        c = classes[n["label"]]
        key = ot.run_name_steps(onto, c["steps"], n["props"][c["key"]])
        n["props"][c["key"]] = key
        node = merged.setdefault(f"{n['label']}|{key}", {"label": n["label"], "key": key, "props": {}, "chunks": []})
        for k, v in n["props"].items():
            node["props"].setdefault(k, v)  # 속성이 다르면 먼저 나온 값을 남김
        if n["from_chunk"] and n["from_chunk"] not in node["chunks"]:
            node["chunks"].append(n["from_chunk"])
        final_id[n["id"]] = f"{n['label']}|{key}"
    rels = sorted({(final_id[a], t, final_id[b]) for a, t, b in filled["rels"] if a in final_id and b in final_id})
    before, after = Counter(n["label"] for n in filled["nodes"]), Counter(n["label"] for n in merged.values())
    say(f"[5단계 합치기] 노드 {sum(before.values())} -> {sum(after.values())} {dict(after)}, "
        f"관계 {len(filled['rels'])} -> {len(rels)} {dict(Counter(r[1] for r in rels))}")
    pid = "Product|196800036"
    say(f"  예) 품목 노드 {before['Product']}개가 {after['Product']}개로 합쳐짐. {pid} 의 AVOID_WITH -> "
        + ", ".join(merged[b]["key"] for a, t, b in rels if a == pid and t == "AVOID_WITH"))
    return {"nodes": merged, "rels": rels}


# ===========================================================================
# 6단계. 검사
# ===========================================================================
def check_graph(onto: ot.Onto, classes: dict, merged: dict) -> dict:
    """6단계. 검사: 합친 그래프를 RDF 로 바꿔 checks.ttl 의 '그래프' 검사 규칙(SHACL)으로 검사함. 데이터는 바꾸지 않음.

    교재 개념: 검사. 허용 값(sh:in), 허용 수(sh:minCount, sh:maxCount). 위반은 보고만 하고 적재는 막지 않음.
    """
    props, data = ot.property_uris(onto), Graph()
    uri = lambda nid: URIRef("urn:node:" + quote(nid))
    for nid, n in merged["nodes"].items():
        data.add((uri(nid), RDF.type, classes[n["label"]]["uri"]))
        for k, v in n["props"].items():
            for value in (v if isinstance(v, list) else [v]):
                data.add((uri(nid), props[k], Literal(str(value))))
    for a, t, b in merged["rels"]:
        data.add((uri(a), props[t], uri(b)))
    shapes = ot.graph_check_shapes(onto)
    _, report, _ = pyshacl.validate(data, shacl_graph=shapes, inference="none")
    violations = []
    for r in report.subjects(RDF.type, SH.ValidationResult):
        violations.append({"node": unquote(str(report.value(r, SH.focusNode))).replace("urn:node:", ""),
                           "message": str(report.value(r, SH.resultMessage)),
                           "value": str(report.value(r, SH.value) or "")})
    say(f"[6단계 검사] 검사 규칙 {len(list(shapes.subjects(RDF.type, SH.NodeShape)))}개, 위반 {len(violations)}건")
    for v in violations[:10]:
        say(f"  위반) {v['node']}: {v['message']}")
    if not violations:
        say("  예) Product|196800036 는 효능군 하나(IN_GROUP 1개)이고 품목기준코드 9자리라 모든 규칙을 통과함")
    return {"violations": violations}


# ===========================================================================
# 7단계. 적재
# ===========================================================================
def load_graph(onto: ot.Onto, classes: dict, chunks: list[dict], merged: dict) -> dict:
    """7단계. 적재: 청크에 임베딩을 달아 Neo4j 에 이 예제의 노드만 지우고 다시 적재하고 벡터 인덱스를 만듦.

    교재 개념: 적재(Load). 키 속성에는 고유 제약을 걸어 같은 키 노드가 둘 생기지 않게 함.
    """
    chunk_label, doc_label = ot.graph_name(onto, ot.DRUG.Chunk), ot.graph_name(onto, ot.DRUG.Document)
    r_doc, r_next, r_from = (ot.graph_name(onto, getattr(ot.DRUG, n)) for n in ("FROM_DOCUMENT", "NEXT_CHUNK", "FROM_CHUNK"))
    embedder = CohereEmbeddings(model=EMBED_MODEL, cohere_api_key=secret("COHERE_API_KEY"), max_retries=5)
    texts = [f"{c['doc_title']} {c['section_title']}\n{c['text']}" for c in chunks]
    vectors = [v for i in range(0, len(texts), 96) for v in embedder.embed_documents(texts[i:i + 96])]
    if len(vectors[0]) != EMBED_DIM:
        raise SystemExit(f"임베딩이 {len(vectors[0])}차원임(인덱스는 {EMBED_DIM}차원)")
    driver = neo4j.GraphDatabase.driver(NEO4J_URI, auth=("neo4j", secret("NEO4J_PASSWORD", NEO4J_ENV)), connection_timeout=30)
    run = lambda q, **kw: [dict(r) for r in driver.execute_query(q, **kw)[0]]
    old = run("SHOW VECTOR INDEXES YIELD name, options WHERE name = $n RETURN options.indexConfig['vector.dimensions'] AS dim", n=VECTOR_INDEX)
    if old and old[0]["dim"] != EMBED_DIM:
        raise SystemExit(f"{VECTOR_INDEX} 인덱스가 {old[0]['dim']}차원으로 이미 있음(이 예제는 {EMBED_DIM}차원). 다른 예제 것이라 건드리지 않고 멈춤")
    before = {l: run(f"MATCH (n:{l}) RETURN count(n) AS c")[0]["c"] for l in ("Chunk", "OntoChunk")}
    # ① 이 예제의 노드만 지움
    for q in (f"MATCH (n:{ENTITY_MARK}) DETACH DELETE n", f"MATCH (n:{chunk_label}) DETACH DELETE n", f"MATCH (n:{doc_label}) DETACH DELETE n"):
        run(q)
    # ② 키 고유 제약과 벡터 인덱스
    keys = {label: c["key"] for label, c in classes.items()} | {chunk_label: "chunk_id", doc_label: "item_seq"}
    for label, key in keys.items():
        run(f"CREATE CONSTRAINT drug_{label.lower()}_{key} IF NOT EXISTS FOR (n:`{label}`) REQUIRE n.`{key}` IS UNIQUE")
    create_vector_index(driver, VECTOR_INDEX, chunk_label, "embedding", EMBED_DIM, "cosine")
    # ③ 문서, 청크
    docs = [{"item_seq": c["item_seq"], "doc_title": c["doc_title"], "source": c["source"]} for c in {c["item_seq"]: c for c in chunks}.values()]
    run(f"UNWIND $rows AS r CREATE (d:`{doc_label}`) SET d = r", rows=docs)
    rows = [{"chunk_id": c["chunk_id"], "item_seq": c["item_seq"], "embedding": v,
             "props": {k: c[k] for k in ("chunk_id", "item_seq", "section", "section_title", "doc_title", "source", "text")}}
            for c, v in zip(chunks, vectors)]
    run(f"UNWIND $rows AS r CREATE (c:`{chunk_label}`) SET c = r.props "
        "WITH c, r CALL db.create.setNodeVectorProperty(c, 'embedding', r.embedding)", rows=rows)
    run(f"UNWIND $rows AS r MATCH (c:`{chunk_label}` {{chunk_id: r.chunk_id}}), (d:`{doc_label}` {{item_seq: r.item_seq}}) "
        f"CREATE (c)-[:`{r_doc}`]->(d)", rows=rows)
    pairs = [{"a": a["chunk_id"], "b": b["chunk_id"]} for a, b in zip(chunks, chunks[1:]) if a["item_seq"] == b["item_seq"]]
    run(f"UNWIND $rows AS r MATCH (a:`{chunk_label}` {{chunk_id: r.a}}), (b:`{chunk_label}` {{chunk_id: r.b}}) CREATE (a)-[:`{r_next}`]->(b)", rows=pairs)
    # ④ 엔티티 노드와 관계
    for label, key in {l: k for l, k in keys.items() if l in classes}.items():
        rows = [{"key": n["key"], "props": n["props"]} for n in merged["nodes"].values() if n["label"] == label]
        run(f"UNWIND $rows AS r MERGE (n:`{label}` {{`{key}`: r.key}}) SET n += r.props SET n:{ENTITY_MARK}", rows=rows)
    groups = {}
    for a, t, b in merged["rels"]:
        groups.setdefault((merged["nodes"][a]["label"], t, merged["nodes"][b]["label"]), []).append(
            {"a": merged["nodes"][a]["key"], "b": merged["nodes"][b]["key"]})
    for (la, t, lb), rows in groups.items():
        run(f"UNWIND $rows AS r MATCH (a:`{la}` {{`{keys[la]}`: r.a}}), (b:`{lb}` {{`{keys[lb]}`: r.b}}) MERGE (a)-[:`{t}`]->(b)", rows=rows)
    from_chunk = [{"label": n["label"], "key": n["key"], "chunk": c} for n in merged["nodes"].values() for c in n["chunks"]]
    for label in {r["label"] for r in from_chunk}:
        run(f"UNWIND $rows AS r MATCH (a:`{label}` {{`{keys[label]}`: r.key}}), (c:`{chunk_label}` {{chunk_id: r.chunk}}) MERGE (a)-[:`{r_from}`]->(c)",
            rows=[r for r in from_chunk if r["label"] == label])
    labels = [{"l": l, "c": run(f"MATCH (n:`{l}`) RETURN count(n) AS c")[0]["c"]} for l in [*classes, chunk_label, doc_label]]
    rel_counts = run("MATCH (a)-[r]->(b) WHERE a:__DrugEntity__ OR a:DrugChunk RETURN type(r) AS t, count(*) AS c ORDER BY t")
    after = {l: run(f"MATCH (n:{l}) RETURN count(n) AS c")[0]["c"] for l in ("Chunk", "OntoChunk")}
    driver.close()
    say(f"[7단계 적재] 노드 {{{', '.join(r['l'] + ': ' + str(r['c']) for r in labels)}}}")
    say(f"  관계 {{{', '.join(r['t'] + ': ' + str(r['c']) for r in rel_counts)}}}, 다른 예제 노드(Chunk, OntoChunk) 전 {before} 후 {after}")
    return {"nodes": {r["l"]: r["c"] for r in labels}, "relationships": {r["t"]: r["c"] for r in rel_counts}, "other_before": before, "other_after": after}


# ===========================================================================
# main
# ===========================================================================
def main() -> None:
    ap = argparse.ArgumentParser(description="안전상비의약품 온톨로지 인덱서")
    ap.add_argument("--until", choices=STAGES, help="이 단계까지 하고 결과를 보여 준 뒤 멈춤(적재 안 함)")
    ap.add_argument("--sample", type=int, help="LLM 추출 청크 N 개만(적재 안 함)")
    ap.add_argument("--no-cache", action="store_true", help="LLM 응답 캐시를 읽지 않음")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔에서도 한글이 깨지지 않게
    DATA.mkdir(exist_ok=True)
    report, started = {"stages": {}}, time.time()

    def stage(name, fn, *a, **kw):
        t = time.time()
        result = fn(*a, **kw)
        report["stages"][name] = {"seconds": round(time.time() - t, 1)}
        return result

    def finish(stop_at: str | None = None):
        report["seconds"] = round(time.time() - started, 1)
        (DATA / "run_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        if stop_at:
            say(f"{'--sample 로 일부만 했으므로' if stop_at == 'sample' else f'--until {stop_at} 까지 하고'} 적재하지 않고 멈춤(결과: indexer/data/run_report.json)")

    ctx = stage("read", read_ontology)
    report["stages"]["read"].update(ctx["summary"])
    if args.until == "read":
        return finish("read")
    chunks = stage("split", split_documents, ctx["rules"])
    report["stages"]["split"].update(documents=13, chunks=len(chunks))
    if args.until == "split":
        return finish("split")
    extracted = stage("extract", extract_entities, chunks, ctx["schema"], ctx["rules"]["llm_sections"], not args.no_cache, args.sample)
    report["stages"]["extract"].update(llm_calls=extracted["calls"], cache_hits=extracted["cache_hits"], pruned=extracted["pruned"],
                                      skipped_empty=extracted["skipped_empty"])
    report["llm_calls"] = extracted["calls"]
    if args.until == "extract":
        return finish("extract")
    filled = stage("fill", fill_graph, ctx["onto"], ctx["classes"], ctx["shapes"], extracted)
    if args.until == "fill":
        return finish("fill")
    merged = stage("merge", merge_graph, ctx["onto"], ctx["classes"], filled)
    report["stages"]["merge"].update(nodes=len(merged["nodes"]), relationships=len(merged["rels"]))
    (DATA / "graph.json").write_text(json.dumps({"nodes": merged["nodes"], "relationships": merged["rels"]}, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.until == "merge":
        return finish("merge")
    checked = stage("check", check_graph, ctx["onto"], ctx["classes"], merged)
    report["violations"] = checked["violations"]
    if args.until == "check" or args.sample:
        return finish("check" if args.until else "sample")
    loaded = stage("load", load_graph, ctx["onto"], ctx["classes"], chunks, merged)
    report["stages"]["load"].update(loaded)
    finish()


if __name__ == "__main__":
    main()
