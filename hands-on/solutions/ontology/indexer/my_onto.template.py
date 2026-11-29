"""온톨로지 인덱싱 실습: 승인된 온톨로지(Turtle)를 읽어 문서를 지식 그래프로 만드는 핵심 5단계(빈칸 10곳). 강사가 주는 뼈대 파일.

이 파일만 채우면 됨. 나머지(청크 읽기, LLM 호출, Neo4j 쓰기, 임베딩, 커뮤니티 요약, 검색엔진)는 강사 코드가 함.
실행: ../.venv/Scripts/python.exe index_onto.py --run {별명}-o1 --mine
      (--mine 이면 이 파일 my_onto.py 를 씀. 없으면 my_onto.template.py 를 복사해 만듦)
단계별로 보기: --until o1(스키마) o2(채우기) o3(걸러내기) o4(합치기) o5(검사)

온톨로지의 어느 낱말을 읽나(onto 는 강사 코드 core_onto.Ontology. Turtle 을 읽어 아래 꼴로 줌)
  shape = {"label": 클래스 라벨, "made_by_fill": card:nodeMadeBy 가 '채우는 단계'인지,
           "only_body": card:onlyBodyUnits, "text": 클래스 설명, "props": [prop, ...]}
  prop  = {"name": 속성이나 관계 이름(card:graphName), "kind": "value"(sh:datatype) 또는 "link"(sh:class),
           "type": Neo4j 자료형, "target": 관계의 도착 라벨, "fill": card:fill, "regex"/"group": card:fillRegex,
           "table"/"match_order": card:fillTable 과 card:matchOrder, "key_order": card:keyOrder,
           "prune": card:pruneIfMissing, "text": 속성 설명}
"""

import asyncio
from collections import Counter

import pyshacl
from neo4j_graphrag.components.graph_pruning import GraphPruning
from neo4j_graphrag.components.schema import GraphSchema
from neo4j_graphrag.components.types import Neo4jGraph

from core_onto import (FILL_PREFIX, LLM_FILL, apply_name_steps, count_violations, fill_relationships,
                       graph_to_dict, move_llm_relationships, present, to_rdf)


# ---------------------------------------------------------------------------
# 1단계. Turtle 의 Shape 에서 문서 스키마(GraphSchema) 만들기 — 빈칸 2곳
# ---------------------------------------------------------------------------
def build_doc_schema(onto, doc: str) -> dict:
    """문서 종류의 Shape 를 neo4j-graphrag GraphSchema(JSON)로 바꿈. LLM 추출기와 가지치기가 이 스키마를 씀."""
    node_types, rel_types, patterns, constraints = [], {}, [], []
    for shape in onto.shapes(doc):
        props = []
        for p in shape["props"]:
            prefix = FILL_PREFIX.get(p["fill"], "")  # LLM 이 뽑지 않는 속성은 설명 앞에 [메타데이터로 채움 ...]
            # 빈칸 1: 값 속성(sh:datatype)은 노드 속성, 잇는 속성(sh:class)은 관계 유형과 패턴(출발, 관계, 도착)
            raise NotImplementedError("빈칸 1을 채울 것")
        node_types.append({"label": shape["label"], "description": shape["text"], "properties": props,
                           "additional_properties": False})
        constraints += make_prune_constraints(shape)  # 3단계 함수
        keys = [p for p in shape["props"] if p["key_order"] is not None]
        # 빈칸 2: 키(card:keyOrder)가 하나뿐인 값 속성이면 UNIQUENESS 제약. 조합 키(둘 이상)는 넣지 않음
        raise NotImplementedError("빈칸 2를 채울 것")
    return {"node_types": node_types, "relationship_types": [rel_types[k] for k in sorted(rel_types)],
            "patterns": sorted(patterns), "constraints": constraints, "additional_node_types": False,
            "additional_relationship_types": False, "additional_patterns": False}


# ---------------------------------------------------------------------------
# 2단계. 채우는 방법(card:fill)대로 값 채우기 — 빈칸 3곳
# ---------------------------------------------------------------------------
def fill_value(onto, prop: dict, unit: dict):
    """채우는 방법대로 값 하나를 구함. LLM 추출 속성이면 None(LLM 이 이미 채웠음)."""
    # 빈칸 3: 채우는 방법에 따라 갈라짐. 규칙 식이 있는 메타데이터 → 본문에서 식으로, 메타데이터 → 청크 메타데이터,
    #         맞추기 표 → 승인된 표 줄에서 짝지은 값
    raise NotImplementedError("빈칸 3을 채울 것")
    return None


def fill_nodes_of(onto, shape: dict, unit: dict) -> list[dict]:
    """채우는 단계가 만드는 클래스의 노드 속성 목록. 노드를 몇 개 만들지는 키(keyOrder 0)를 채우는 방법이 정함."""
    values = [p for p in shape["props"] if p["kind"] == "value"]
    key = next(p for p in values if p["key_order"] == 0)
    if key["table"] and key["match_order"]:  # 표의 이름을 본문에서 찾은 만큼. 키는 짝지은 값, 다른 표 속성은 찾은 이름
        names = onto.find_table_names(key, unit["text"])
        return [{p["name"]: (onto.table_pairs(p)[name] if p is key else name) for p in values if p["table"]}
                for name in names]
    if key["regex"]:  # 식에 걸린 값마다 하나(예: 상담 주제 머리줄)
        return [{key["name"]: value} for value in onto.regex_all(key, unit["text"])]
    one = {p["name"]: fill_value(onto, p, unit) for p in values}
    one = {k: v for k, v in one.items() if present(v)}
    return [one] if key["name"] in one else []  # 키를 못 채우면 만들지 않음


def fill_unit(onto, doc: str, unit: dict, graph: dict) -> dict:
    """LLM 추출 직후의 그래프(graph)를 채움. 순서: LLM 추출 → 채우기(여기) → 가지치기(3단계)."""
    shapes = {s["label"]: s for s in onto.shapes(doc)}
    # 빈칸 4: 채우는 단계가 노드를 만드는 클래스. card:nodeMadeBy 가 '채우는 단계'이거나,
    #         문서 종류가 LLM 추출을 하지 않으면(card:llmExtraction false, 약관) 모든 클래스
    raise NotImplementedError("빈칸 4를 채울 것")
    dropped = {n["id"]: n["label"] for n in graph["nodes"] if n["label"] in made}  # 그 클래스의 LLM 노드는 버림
    nodes = [n for n in graph["nodes"] if n["label"] not in made]
    filled = {}
    for label in sorted(made):
        if shapes[label]["only_body"] and not unit["body"]:
            continue
        filled[label] = [{"id": f"{unit['unit_id']}:fill:{label}:{i}", "label": label, "properties": props}
                         for i, props in enumerate(fill_nodes_of(onto, shapes[label], unit))]
        nodes += filled[label]
    for node in nodes:  # LLM 이 만든 노드: LLM 추출이 아닌 속성은 지우고 채우는 방법대로 다시 넣음
        if node["label"] in made or node["label"] not in shapes:
            continue
        for p in shapes[node["label"]]["props"]:
            # 빈칸 5: 값 속성 가운데 채우는 방법이 LLM 추출이 아닌 것만 고쳐 넣음
            raise NotImplementedError("빈칸 5를 채울 것")
    rels = move_llm_relationships(graph["relationships"], dropped, filled, shapes)  # 제공: 버린 노드의 관계 옮기기
    new_nodes, fill_rels = fill_relationships(onto, shapes, filled, nodes, unit)  # 제공: 채우는 관계 더하기
    return {"nodes": nodes + new_nodes, "relationships": rels + fill_rels}


# ---------------------------------------------------------------------------
# 3단계. 걸러내기(값이 빠지면 노드를 지우는 제약) — 빈칸 2곳
# ---------------------------------------------------------------------------
def make_prune_constraints(shape: dict) -> list[dict]:
    """card:pruneIfMissing true 인 속성마다 EXISTENCE 제약. DB 제약이 아니라 가지치기가 쓰는 표시임."""
    # 빈칸 6: 값 속성 가운데 pruneIfMissing 이 달린 것마다 EXISTENCE 제약 하나
    raise NotImplementedError("빈칸 6을 채울 것")


def prune_graph(graph: dict, schema: dict) -> tuple[dict, dict]:
    """GraphPruning 으로 스키마 밖 노드, 관계, 속성과 EXISTENCE 제약에 걸린 노드(값이 빠진 노드)를 지움."""
    # 빈칸 7: GraphPruning 에 그래프와 스키마를 넣어 돌림(라이브러리가 비동기라 asyncio.run)
    raise NotImplementedError("빈칸 7을 채울 것")
    stats = result.pruning_stats
    return graph_to_dict(result.graph), {
        "nodes": Counter(f"{p.label}:{p.pruned_reason.value}" for p in stats.pruned_nodes),
        "properties": Counter(f"{p.label}.{p.item}" for p in stats.pruned_properties),
        "relationships": Counter(f"{p.label}:{p.pruned_reason.value}" for p in stats.pruned_relationships)}


# ---------------------------------------------------------------------------
# 4단계. 대표 이름 규칙으로 같은 대상 합치기 — 빈칸 2곳
# ---------------------------------------------------------------------------
def merge_key(onto, node: dict, shape: dict) -> tuple:
    """대표 이름 속성(card:nameProperty)을 고른 꼴로 바꾸고(노드 속성을 바꿈), 키 속성 값으로 합치기 키를 만듦."""
    name_prop, steps = onto.name_rule(node["label"])
    if name_prop and present(node["properties"].get(name_prop)):
        plain = [s for s in steps if not (isinstance(s, list) and s[0] == "table_exact")]  # 표 찾기는 이미 끝남
        # 빈칸 8: 대표 이름 단계(card:nameSteps)를 앞에서부터 차례로 적용(예: '가상 편의점 업종' → '편의점')
        raise NotImplementedError("빈칸 8을 채울 것")
    keys = sorted((p for p in shape["props"] if p["key_order"] is not None), key=lambda p: p["key_order"])
    values = [node["properties"].get(p["name"]) for p in keys]
    # 빈칸 9: 키 값이 하나라도 비면 합치지 않음(노드 자신만의 키). 다 있으면 (라벨, 키 값...)
    raise NotImplementedError("빈칸 9를 채울 것")


# ---------------------------------------------------------------------------
# 5단계. 검사 틀(SHACL)로 검사하기 — 빈칸 1곳
# ---------------------------------------------------------------------------
def check_doc(onto, doc: str, merged: dict) -> dict:
    """합친 결과를 RDF 로 바꿔(제공) 검사 틀로 검사하고 위반을 셈(제공)."""
    data, key_only = to_rdf(onto, doc, merged)
    # 빈칸 10: 검사 틀 고르기. 이 문서 종류의 Shape 와 공통 검사 조건(checks.ttl)만 씀(다른 문서 Shape 는 넣지 않음)
    raise NotImplementedError("빈칸 10을 채울 것")
    conforms, report, _ = pyshacl.validate(data, shacl_graph=shapes, ont_graph=onto.onto, advanced=False,
                                           inference="none")
    return count_violations(onto, report, shapes, key_only)
