"""온톨로지와 상관없는 인덱싱 단계의 강사 코드(교육생은 손대지 않음).

graphrag/indexer/core_graph.py에서 옮겨 온 함수임. 바꾼 것은 두 가지뿐임.
  1. 그래프 라벨과 벡터 인덱스 이름: GraphRAG 예제의 자료와 섞이지 않게 ENTITY_LABEL, CHUNK_LABEL, COMMUNITY_LABEL을 씀
  2. K4 쓰기: neo4j-graphrag의 Neo4jWriter는 모든 노드에 __Entity__ 라벨을 붙여 GraphRAG 예제의 벡터 인덱스에 섞이므로
     같은 일을 Cypher로 직접 함(write_graph)

단계와 함수
  ① 세대 ID 발급   issue_generation
  ② 공통 단계      prepare_chunks
  K4 적재          write_graph
  K6 설명 임베딩    entity_description, k6_embed_descriptions
  K8 커뮤니티 요약  detect_communities, build_community_rows, k8_write_communities
  S1 ~ S3          embed_with_reuse, build_search_docs, apply_search
  ④ 검증, ⑤ 게시   verify_chunk_ids, publish_active
"""

import hashlib
import json
import os
import re
from pathlib import Path

from opensearchpy import helpers

# 이 예제가 Neo4j에 쓰는 라벨. GraphRAG 예제(__Entity__, Chunk, Community)와 이름이 겹치지 않음
ENTITY_LABEL = "__OntoEntity__"  # 추출한 노드 모두에 붙이는 공통 라벨(K6 벡터 인덱스 대상)
CHUNK_LABEL = "OntoChunk"  # 검색용 청크 노드
COMMUNITY_LABEL = "OntoCommunity"  # K8 커뮤니티 노드
SYSTEM_PROPS = {"generation", "run_id", "embedding", "units", "doc_types"}  # 설명 글에서 빼는 관리용 속성


def sha256_text(text: str) -> str:
    """글의 SHA-256 해시(16진수 64자)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# ① 세대 ID 발급, ② 공통 단계
# ---------------------------------------------------------------------------
def issue_generation(run: str, active: dict | None, input_sha256: str, config_signature: str,
                     full_reindex: bool, tag: str) -> dict:
    """실행 이름으로 세대 ID를 만들고, 입력과 설정이 활성 세대와 같으면 할 일 없음(skip)으로 봄."""
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", run).strip("-") or "run"
    generation = f"gen-{tag}-{safe_name}-{sha256_text(run)[:8]}"
    skip = (active is not None and not full_reindex and active.get("input_sha256") == input_sha256
            and active.get("config_signature") == config_signature)
    return {"generation": generation, "skip": skip}


def prepare_chunks(rows: list[dict]) -> list[dict]:
    """Chroma 행을 인덱싱 입력 청크로 바꿈. doc_id와 chunk_id 규칙은 GraphRAG 예제와 같음."""
    repeat_counter: dict[tuple[str, str], int] = {}
    next_index: dict[str, int] = {}
    chunks = []
    for row in rows:
        metadata = dict(row["metadata"])
        text = row["text"]
        doc_key = str(metadata["source"])[:2]
        doc_part = str(metadata["record_id"]) if doc_key == "D3" else sha256_text(str(metadata["source"]))[:16]
        doc_id = doc_key + "_" + doc_part
        text_hash = sha256_text(text)
        repeat = repeat_counter.get((doc_id, text_hash), 0)
        repeat_counter[(doc_id, text_hash)] = repeat + 1
        chunk_id = f"{doc_id}_{text_hash[:16]}_{repeat:04d}"
        metadata["doc_key"] = doc_key
        metadata["chunk_index"] = next_index.get(doc_id, 0)
        next_index[doc_id] = metadata["chunk_index"] + 1
        metadata["chroma_id"] = row["chroma_id"]
        metadata["chunk_id"] = chunk_id
        chunks.append({"chunk_id": chunk_id, "doc_id": doc_id, "doc_type": metadata.get("doc_type"),
                       "text": text, "text_hash": text_hash, "metadata": metadata})
    return chunks


# ---------------------------------------------------------------------------
# K4 적재
# ---------------------------------------------------------------------------
REL_TYPE = re.compile(r"^[A-Z][A-Z0-9_]*$")  # 관계 이름은 Cypher에 그대로 넣으므로 꼴을 검사함


def write_graph(driver, generation: str, run_id: str, chunks: list[dict], nodes: list[dict],
                relationships: list[dict]) -> dict:
    """청크 노드, 엔티티 노드, 관계를 한 번에 씀.

    nodes는 [{"key": 합치기 키 글, "label": 클래스 라벨, "props": 속성, "chunk_ids": 나온 청크 ID}, ...],
    relationships는 [{"from": 키 글, "type": 관계 이름, "to": 키 글}, ...]. 엔티티는 나온 청크마다 FROM_CHUNK로 이음.
    """
    ids: dict[str, str] = {}  # 키 글 또는 청크 ID → Neo4j elementId
    chunk_rows = [{"chunk_id": c["chunk_id"], "doc_id": c["doc_id"], "doc_type": c["doc_type"]} for c in chunks]
    for start in range(0, len(chunk_rows), 1000):
        records, _, _ = driver.execute_query(
            f"UNWIND $rows AS row CREATE (c:{CHUNK_LABEL}) SET c = row, c.generation = $g, c.run_id = $r "
            "RETURN row.chunk_id AS k, elementId(c) AS id", rows=chunk_rows[start:start + 1000], g=generation, r=run_id)
        ids.update({rec["k"]: rec["id"] for rec in records})
    entity_rows = [{"k": n["key"], "labels": [n["label"], ENTITY_LABEL], "props": n["props"]} for n in nodes]
    for start in range(0, len(entity_rows), 1000):
        records, _, _ = driver.execute_query(
            "UNWIND $rows AS row CREATE (n) SET n = row.props, n.generation = $g, n.run_id = $r "
            "WITH n, row CALL apoc.create.addLabels(n, row.labels) YIELD node RETURN row.k AS k, elementId(node) AS id",
            rows=entity_rows[start:start + 1000], g=generation, r=run_id)
        ids.update({rec["k"]: rec["id"] for rec in records})
    by_type: dict[str, list[dict]] = {}
    for rel in relationships:
        by_type.setdefault(rel["type"], []).append({"a": ids[rel["from"]], "b": ids[rel["to"]]})
    for node in nodes:
        for chunk_id in node["chunk_ids"]:
            by_type.setdefault("FROM_CHUNK", []).append({"a": ids[node["key"]], "b": ids[chunk_id]})
    counts = {}
    for rel_type, rows in sorted(by_type.items()):
        if not REL_TYPE.match(rel_type):
            raise ValueError(f"관계 이름 꼴이 다름: {rel_type}")
        for start in range(0, len(rows), 2000):
            driver.execute_query(
                f"UNWIND $rows AS row MATCH (a) WHERE elementId(a) = row.a MATCH (b) WHERE elementId(b) = row.b "
                f"CREATE (a)-[:{rel_type}]->(b)", rows=rows[start:start + 2000])
        counts[rel_type] = len(rows)
    return counts


# ---------------------------------------------------------------------------
# K6 엔티티 설명 임베딩
# ---------------------------------------------------------------------------
def entity_description(label: str, props: dict) -> str:
    """엔티티 하나를 「라벨: 속성=값, 속성=값」 설명 글로 바꿈(관리용 속성은 뺌)."""
    parts = [f"{name}={props[name]}" for name in sorted(props) if name not in SYSTEM_PROPS]
    return f"{label}: " + ", ".join(parts)


def k6_embed_descriptions(driver, generation: str, embed_texts, dimension: int, index_name: str) -> int:
    """임베딩이 없는 엔티티의 설명 글을 임베딩해 저장하고 벡터 인덱스를 만듦."""
    records, _, _ = driver.execute_query(
        f"MATCH (n:{ENTITY_LABEL} {{generation: $g}}) WHERE n.embedding IS NULL "
        "RETURN elementId(n) AS id, [l IN labels(n) WHERE NOT l STARTS WITH '__'][0] AS label, "
        "properties(n) AS props", g=generation)
    rows = [dict(record) for record in records]
    if not rows:
        return 0
    vectors = embed_texts([entity_description(row["label"], row["props"]) for row in rows])
    save_rows = [{"id": row["id"], "vec": vector} for row, vector in zip(rows, vectors)]
    for start in range(0, len(save_rows), 500):
        driver.execute_query(
            "UNWIND $rows AS row MATCH (n) WHERE elementId(n) = row.id "
            "CALL db.create.setNodeVectorProperty(n, 'embedding', row.vec)", rows=save_rows[start:start + 500])
    driver.execute_query(
        f"CREATE VECTOR INDEX {index_name} IF NOT EXISTS FOR (n:{ENTITY_LABEL}) ON n.embedding "
        "OPTIONS {indexConfig: {`vector.dimensions`: $d, `vector.similarity_function`: 'cosine'}}", d=dimension)
    return len(rows)


# ---------------------------------------------------------------------------
# K8 커뮤니티 요약
# ---------------------------------------------------------------------------
def detect_communities(driver, graph_name: str, entity_ids: list[str], edges: list[tuple[int, int]],
                       seed: int) -> list[list[int]]:
    """GDS Leiden으로 엔티티를 묶음으로 나눔. 반환값은 엔티티 번호 묶음 목록(묶음 안은 번호순)."""
    if not entity_ids:
        return []
    rows = [{"s": number, "t": None} for number in range(len(entity_ids))] + [{"s": a, "t": b} for a, b in edges]
    try:
        driver.execute_query(
            "UNWIND $rows AS row MATCH (s) WHERE elementId(s) = $ids[row.s] "
            "OPTIONAL MATCH (t) WHERE row.t IS NOT NULL AND elementId(t) = $ids[row.t] "
            "WITH gds.graph.project($name, s, t, {}, {undirectedRelationshipTypes: ['*']}) AS g "
            "RETURN g.nodeCount AS n", rows=rows, ids=entity_ids, name=graph_name)
        records, _, _ = driver.execute_query(
            "CALL gds.leiden.stream($name, {randomSeed: $seed, concurrency: 1}) YIELD nodeId, communityId "
            "RETURN elementId(gds.util.asNode(nodeId)) AS id, communityId AS c", name=graph_name, seed=seed)
    finally:
        driver.execute_query("CALL gds.graph.drop($name, false) YIELD graphName RETURN graphName", name=graph_name)
    position = {entity_id: number for number, entity_id in enumerate(entity_ids)}
    by_community: dict[int, list[int]] = {}
    for record in records:
        by_community.setdefault(record["c"], []).append(position[record["id"]])
    groups = [sorted(members) for members in by_community.values()]
    groups.sort(key=lambda members: members[0])
    return groups


def build_community_rows(groups: list[list[int]], group_hashes: list[str], entities: list[dict],
                         reports: dict, min_size: int) -> list[dict]:
    """보고서가 있는 묶음(min_size개 이상)을 Neo4j에 쓸 행으로 만듦."""
    rows = []
    for members, member_hash in zip(groups, group_hashes):
        if len(members) < min_size:
            continue
        report = reports[member_hash]
        rows.append({"community_id": "comm-" + member_hash[:12], "title": report["title"], "summary": report["summary"],
                     "findings": report["findings"], "member_hash": member_hash, "size": len(members),
                     "vec": report["embedding"], "members": [entities[number]["id"] for number in members]})
    return rows


def k8_write_communities(driver, generation: str, run_id: str, rows: list[dict], dimension: int,
                         index_name: str) -> None:
    """이 세대의 옛 커뮤니티를 지우고 새 커뮤니티 노드와 IN_COMMUNITY 관계를 쓰고 벡터 인덱스를 만듦."""
    driver.execute_query(f"MATCH (c:{COMMUNITY_LABEL} {{generation: $g}}) DETACH DELETE c", g=generation)
    if rows:
        driver.execute_query(
            "UNWIND $rows AS row "
            f"CREATE (c:{COMMUNITY_LABEL} {{community_id: row.community_id, title: row.title, summary: row.summary, "
            "findings: row.findings, member_hash: row.member_hash, size: row.size, generation: $g, run_id: $run}) "
            "WITH c, row CALL db.create.setNodeVectorProperty(c, 'embedding', row.vec) "
            "WITH c, row UNWIND row.members AS member_id MATCH (e) WHERE elementId(e) = member_id "
            "CREATE (e)-[:IN_COMMUNITY]->(c)", rows=rows, g=generation, run=run_id)
    driver.execute_query(
        f"CREATE VECTOR INDEX {index_name} IF NOT EXISTS FOR (c:{COMMUNITY_LABEL}) ON c.embedding "
        "OPTIONS {indexConfig: {`vector.dimensions`: $d, `vector.similarity_function`: 'cosine'}}", d=dimension)


# ---------------------------------------------------------------------------
# S1 ~ S3 검색엔진 인덱싱
# ---------------------------------------------------------------------------
def embed_with_reuse(texts: list[str], hashes: list[str], old_vectors: dict[str, list[float]],
                     embed_texts) -> tuple[list[list[float]], int]:
    """본문 해시가 옛 벡터에 있으면 다시 쓰고 없는 본문만 새로 임베딩함. 반환값: (벡터 목록, 새로 임베딩한 수)."""
    todo = [i for i, text_hash in enumerate(hashes) if text_hash not in old_vectors]
    new_vectors = embed_texts([texts[i] for i in todo]) if todo else []
    fresh = dict(zip(todo, new_vectors))
    return [fresh[i] if i in fresh else old_vectors[h] for i, h in enumerate(hashes)], len(todo)


def build_search_docs(chunks: list[dict], hashes: list[str], vectors: list[list[float]], tokenizer,
                      meta_fields: tuple) -> list[dict]:
    """청크마다 검색엔진 문서 한 건(벡터 + 낱말 + 메타데이터)을 만듦."""
    docs = []
    for chunk, text_hash, vector in zip(chunks, hashes, vectors):
        doc = {"chunk_id": chunk["chunk_id"], "doc_id": chunk["doc_id"], "text_hash": text_hash, "text": chunk["text"],
               "text_tokens": " ".join(tokenizer.tokenize(chunk["text"])), "embedding": vector}
        for field in meta_fields:
            value = chunk["metadata"].get(field)
            if value is not None and value != "":
                doc[field] = str(value)
        docs.append(doc)
    return docs


def apply_search(os_client, index: str, docs: list[dict], mapping: dict) -> dict:
    """문서(doc_id)마다 옛 청크를 지우고 새 청크를 bulk로 넣은 뒤 refresh함."""
    if not os_client.indices.exists(index=index):
        os_client.indices.create(index=index, body=mapping)
    doc_ids = sorted({doc["doc_id"] for doc in docs})
    deleted = 0
    for doc_id in doc_ids:
        result = os_client.delete_by_query(index=index, body={"query": {"term": {"doc_id": doc_id}}},
                                           refresh=True, conflicts="proceed")
        deleted += int(result.get("deleted", 0))
    helpers.bulk(os_client, [{"_index": index, "_id": d["chunk_id"], "_source": d} for d in docs], max_retries=3)
    os_client.indices.refresh(index=index)
    return {"deleted": deleted, "indexed": len(docs), "documents": len(doc_ids)}


# ---------------------------------------------------------------------------
# ④ 검증, ⑤ 게시
# ---------------------------------------------------------------------------
def verify_chunk_ids(all_ids: set[str], search_ids: set[str], kg_list: list[str]) -> dict:
    """입력 청크, 검색엔진, 그래프 청크 노드의 chunk_id가 모두 같은지 검사함."""
    kg_ids = set(kg_list)
    seen: dict[str, int] = {}
    for chunk_id in kg_list:
        seen[chunk_id] = seen.get(chunk_id, 0) + 1
    report = {"search_equal": search_ids == all_ids, "kg_equal": kg_ids == all_ids,
              "search_missing": sorted(all_ids - search_ids), "search_extra": sorted(search_ids - all_ids),
              "kg_missing": sorted(all_ids - kg_ids), "kg_extra": sorted(kg_ids - all_ids),
              "kg_duplicate_chunk_nodes": sorted(k for k, n in seen.items() if n > 1)}
    report["ok"] = report["search_equal"] and report["kg_equal"] and not report["kg_duplicate_chunk_nodes"]
    return report


def publish_active(record: dict, active_file: Path) -> None:
    """활성 세대 파일 하나만 새 세대 기록으로 바꿔 끼움(임시 파일에 쓴 뒤 os.replace)."""
    active_file = Path(active_file)
    active_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = active_file.with_suffix(active_file.suffix + ".tmp")
    temp_file.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp_file, active_file)
