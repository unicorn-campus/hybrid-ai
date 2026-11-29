"""온톨로지 검색의 강사 코드: 승인된 온톨로지를 읽어 질문을 지식 경로로 보내고 근거를 모으는 함수 모음.

값을 코드에 박지 않음. 역량 질문과 지식 경로(schema/competency_questions.md), 클래스와 관계와 연결 지점(ttl/card.ttl),
조회 매핑(ttl/shapes/rdb.ttl 의 card:view, card:column 과 schema/rdb/rdb_mapping.json 의 세션 조건과 주의),
맞추기 표(ttl/maps/), 알려진 한계(schema/approval.json)는 모두 파일에서 읽음.
Turtle 읽기는 인덱서의 core_onto.Ontology 를 그대로 씀(같은 승인본을 같은 방법으로 읽어야 이름이 맞음).

이 파일이 맡는 일
  온톨로지 핵심 8함수(강사 답)  cq_choices, crossing_points, cross, allowed_columns, check_sql, build_select,
                                relation_steps, known_limit_anchors. 교육생은 같은 이름을 my_search.py 에 채움
  계약 읽기                     read_cq_paths, read_rdb_contract
  문서와 그래프                 hybrid_search(벡터 + BM25 + RRF + 리랭크), walk_graph, collect_all, raw_passages
  RDB                           run_select(읽기 전용 세션, 세션 조건, 줄 수 제한)
  답 확인                       verify_answer(인용과 숫자), key_facts, grade(평가 판정)
"""

import hashlib
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from rdflib import Literal, URIRef
from rdflib.namespace import OWL, RDF, RDFS

SYSTEM_PROPS = {"generation", "run_id", "embedding", "units", "doc_types"}  # 근거 글에 넣지 않는 관리용 속성
SQL_WORDS = {  # 조회문에 나와도 되는 SQL 낱말과 함수(열 이름 검사에서 뺌)
    "select", "distinct", "from", "where", "and", "or", "not", "in", "is", "null", "as", "group", "by", "order",
    "asc", "desc", "limit", "having", "join", "inner", "left", "on", "case", "when", "then", "else", "end",
    "between", "like", "true", "false", "sum", "count", "avg", "min", "max", "round", "coalesce", "cast",
    "integer", "numeric", "bigint", "text", "date", "over", "partition", "nulls", "first", "last", "filter"}
FORBIDDEN_SQL = re.compile(  # 쓰기, 구조 바꾸기, 설정 바꾸기, 서버 함수
    r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|copy|call|do|set|reset|execute|"
    r"prepare|lock|vacuum|analyze|comment|refresh|listen|notify|into)\b|pg_\w+|set_config|current_setting|dblink",
    re.I)


# ===========================================================================
# 계약 읽기: 역량 질문과 지식 경로(md 표), RDB 세션 조건과 주의(json)
# ===========================================================================
def read_cq_paths(schema_dir: Path) -> dict:
    """competency_questions.md 4절 표에서 {CQ 번호: {"question", "path"}} 를 읽음."""
    out = {}
    for line in (Path(schema_dir) / "competency_questions.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and re.fullmatch(r"CQ-\d+", cells[0]):
            out[cells[0]] = {"question": cells[2], "path": cells[3]}
    if not out:
        raise SystemExit("competency_questions.md 에서 역량 질문 표를 읽지 못함")
    return out


def read_rdb_contract(rdb_mapping: dict) -> dict:
    """rdb_mapping.json 에서 세션 조건 이름, 기본 기준일, 클래스별 주의(filters, availability)를 읽음."""
    verified = rdb_mapping.get("verified_with", {})
    notes = {c["class"].split(":")[-1]: c.get("filters", []) + [c.get("availability", "")]
             for c in rdb_mapping.get("classes", [])}
    return {"session_names": [s["name"] for s in rdb_mapping.get("session_conditions", [])],
            "base_date": verified.get("base_date"), "coverage_start": verified.get("coverage_start"), "notes": notes}


# ===========================================================================
# 온톨로지 핵심 1. 역량 질문마다 클래스, 관계, 연결 지점 모으기(card:competencyQuestion)
# ===========================================================================
def cq_choices(onto, cq_paths: dict) -> list[dict]:
    """질문을 보낼 길의 보기 목록. 역량 질문마다 그 질문에 쓰이는 클래스, 관계, 연결 지점을 Turtle 에서 모음.

    반환: [{"cq", "question", "path", "classes": [라벨], "relations": [관계 이름], "points": [CP 번호]}]
    """
    g = onto.onto
    choices = []
    for cq, row in cq_paths.items():
        users = set(g.subjects(onto_pred(onto, "competencyQuestion"), Literal(cq)))
        classes = sorted(onto.graph_name(s) for s in users if (s, RDF.type, OWL.Class) in g)
        relations = sorted(onto.graph_name(s) for s in users if (s, RDF.type, OWL.ObjectProperty) in g)
        points = sorted(str(s).split("#")[-1] for s in users if (s, RDF.type, onto_pred(onto, "CrossingPoint")) in g)
        choices.append({"cq": cq, "question": row["question"], "path": row["path"],
                        "classes": classes, "relations": relations, "points": points})
    return choices


def onto_pred(onto, name: str) -> URIRef:
    """card: 이름공간의 IRI(예: card:competencyQuestion). 이름공간은 인덱서와 같은 core_onto.CARD."""
    from core_onto import CARD
    return CARD[name]


# ===========================================================================
# 온톨로지 핵심 2. 연결 지점 읽기와 한 원천의 키를 다른 원천의 키로 바꾸기
# ===========================================================================
def crossing_points(onto, cq: str) -> list[dict]:
    """그 역량 질문의 연결 지점(card:CrossingPoint). 출발 자리와 도착 자리는 속성의 그래프 이름으로 줌."""
    g, card = onto.onto, lambda n: onto_pred(onto, n)
    points = []
    for cp in g.subjects(RDF.type, card("CrossingPoint")):
        if Literal(cq) not in set(g.objects(cp, card("competencyQuestion"))):
            continue
        table = g.value(cp, card("matchTable"))
        points.append({"id": str(cp).split("#")[-1], "kind": str(g.value(cp, card("matchKind"))),
                       "from_source": str(g.value(cp, card("fromSource"))),
                       "to_source": str(g.value(cp, card("toSource"))),
                       "from_place": onto.graph_name(g.value(cp, card("fromPlace"))),
                       "to_place": onto.graph_name(g.value(cp, card("toPlace"))),
                       "rule": str(g.value(cp, card("rule")) or ""), "table": str(table) if table else None})
    return sorted(points, key=lambda p: p["id"])


RULE_FORM = re.compile(r'"(?P<prefix>[^"]*)"\s*\+\s*(?P<fn>sha256|sha1|md5)\(\w+\)\.hexdigest\(\)\[:(?P<n>\d+)\]')


def cross(onto, point: dict, value: str):
    """연결 지점의 식별 규칙(card:matchKind)대로 출발 키 값을 도착 키 값으로 바꿈. 못 바꾸면 None.

    값 같음: 그대로. 변환 규칙: card:rule 의 식(접두어 + 해시 앞 n자리). 맞추기 표: 출발 클래스의 대표 이름 단계를
    적용한 뒤 승인된 표 줄에서 글자 전체가 같은 값만.
    """
    if point["kind"] == "값 같음":
        return value
    if point["kind"] == "변환 규칙":
        m = RULE_FORM.search(point["rule"])
        if not m:
            return None
        digest = hashlib.new(m.group("fn"), value.encode("utf-8")).hexdigest()
        return m.group("prefix") + digest[: int(m.group("n"))]
    if point["kind"] == "맞추기 표":
        label = class_of_property(onto, point["from_place"])
        _, steps = onto.name_rule(label) if label else (None, [])
        from core_onto import apply_name_steps  # 인덱서와 같은 대표 이름 단계
        name = apply_name_steps([s for s in steps if not (isinstance(s, list) and s[0] == "table_exact")], value)
        return onto.tables[point["table"]]["pairs"].get(name)
    return None


def class_of_property(onto, prop_name: str) -> str | None:
    """속성 이름(graphName)의 정의역(rdfs:domain) 클래스 라벨."""
    for s in onto.onto.subjects(onto_pred(onto, "graphName"), Literal(prop_name)):
        domain = onto.onto.value(s, RDFS.domain)
        if domain is not None:
            return onto.graph_name(domain)
    return None


# ===========================================================================
# 온톨로지 핵심 3. 조회 매핑에서 쓸 수 있는 뷰와 열 읽기(shapes/rdb.ttl)
# ===========================================================================
def allowed_columns(onto, classes: list[str]) -> dict:
    """그 클래스들의 RDB Shape 에 적힌 card:view 와 card:column 을 {뷰: {열: 설명}} 으로 모음."""
    g, card = onto.files["shapes/rdb.ttl"], lambda n: onto_pred(onto, n)
    from core_onto import SH
    out = {}
    for shape in g.subjects(RDF.type, SH.NodeShape):
        if onto.graph_name(g.value(shape, SH.targetClass)) not in classes:
            continue
        primary = g.value(shape, card("primaryView"))
        for ps in g.objects(shape, SH.property):
            view, column = g.value(ps, card("view")), g.value(ps, card("column"))
            if g.value(ps, card("keyOrder")) is not None and view != primary:
                continue  # 대표 뷰 밖에 있는 키(내부 뷰의 회원 키, 카드 키)는 조회에 쓰지 않음
            if view is not None and column is not None:
                path = g.value(ps, SH.path)
                datatype = g.value(ps, SH.datatype)
                kind = f", {str(datatype).split('#')[-1]}" if datatype is not None else ""
                out.setdefault(str(view), {})[str(column)] = f"{onto.label(path)}({onto.graph_name(path)}{kind})"
    return out


# ===========================================================================
# 온톨로지 핵심 4. 조회문 걸러 내기(읽기만, 매핑에 있는 뷰와 열만)
# ===========================================================================
def check_sql(sql: str, allowed: dict) -> str | None:
    """조회문이 안전한지 봄. 문제가 있으면 까닭(글), 없으면 None."""
    text = sql.strip().rstrip(";").strip()
    if ";" in text or "--" in text or "/*" in text:
        return "문장 하나만 쓰고 주석을 넣지 않아야 함"
    if not re.match(r"(?is)^select\b", text):
        return "SELECT 로 시작하는 조회만 허용함"
    if FORBIDDEN_SQL.search(text):
        return "쓰기, 설정 바꾸기, 서버 함수는 허용하지 않음"
    body = re.sub(r"'[^']*'", " ", text)  # 글자 값은 이름 검사에서 뺌
    if "*" in re.sub(r"(?i)count\s*\(\s*\*\s*\)", " ", body):
        return "* 대신 조회 매핑에 있는 열 이름을 적어야 함"
    tables = re.findall(r"(?i)\b(?:from|join)\s+([A-Za-z_][\w.]*)", body)
    bad_views = [t for t in tables if t not in allowed]
    if not tables or bad_views:
        return f"조회 매핑에 없는 뷰: {', '.join(bad_views) or '(뷰 없음)'}"
    aliases = set(re.findall(r"(?i)\bas\s+([A-Za-z_]\w*)", body))
    aliases |= set(re.findall(r"(?i)\b(?:from|join)\s+[A-Za-z_][\w.]*\s+(?!on\b|where\b|join\b|group\b|order\b|"
                              r"limit\b|left\b|inner\b)([A-Za-z_]\w*)", body))
    columns = {c for v in tables for c in allowed[v]}
    names = set(re.findall(r"[A-Za-z_]\w*", re.sub(r"(?i)\b(?:from|join)\s+[A-Za-z_][\w.]*", " ", body)))
    bad = sorted(n for n in names if n.lower() not in SQL_WORDS and n not in columns and n not in aliases)
    return f"조회 매핑에 없는 열: {', '.join(bad)}" if bad else None


def build_select(view: str, columns: list[str], limit: int) -> str:
    """뷰 하나에서 열 몇 개를 읽는 조회문(줄 수 제한 포함)."""
    return f"SELECT {', '.join(columns)} FROM {view} LIMIT {int(limit)}"


# ===========================================================================
# 온톨로지 핵심 5. 클래스와 관계로 그래프 길 찾기(rdfs:domain, rdfs:range)
# ===========================================================================
def relation_steps(onto, choice: dict, start: str, max_depth: int = 3) -> list[dict]:
    """시작 클래스에서 그 역량 질문의 관계만 따라 걸을 차례. 문서에서 온 관계만 씀(RDB 관계는 그래프에 없음).

    반환: [{"rel": 관계 이름, "from": 라벨, "to": 라벨, "forward": 관계 방향과 걷는 방향이 같은지}]
    """
    g = onto.onto
    rels = []
    for name in choice["relations"]:
        iri = next(g.subjects(onto_pred(onto, "graphName"), Literal(name)), None)
        sources = {str(x) for x in g.objects(iri, onto_pred(onto, "source"))} if iri is not None else set()
        if iri is None or iri in onto.distrusted or not any(s.startswith("문서:") for s in sources):
            continue
        rels.append((name, onto.graph_name(g.value(iri, RDFS.domain)), onto.graph_name(g.value(iri, RDFS.range))))
    steps, seen, frontier = [], {start}, [start]
    for _ in range(max_depth):
        nxt = []
        for here in frontier:
            for name, dom, rng in rels:
                if dom == here and rng not in seen:
                    steps.append({"rel": name, "from": dom, "to": rng, "forward": True})
                    seen.add(rng), nxt.append(rng)
                elif rng == here and dom not in seen:
                    steps.append({"rel": name, "from": rng, "to": dom, "forward": False})
                    seen.add(dom), nxt.append(dom)
                elif dom == rng == here:
                    steps.append({"rel": name, "from": dom, "to": rng, "forward": True})
        frontier = nxt
    return steps


# ===========================================================================
# 온톨로지 핵심 6. 알려진 한계 다루기(approval.json 의 믿지 말 것)
# ===========================================================================
def known_limit_anchors(onto, cq: str) -> dict:
    """그 역량 질문에 걸린 알려진 한계와, 그 대신 원문을 읽을 클래스(그래프에 남아 있는 쪽).

    클래스면 그 클래스로 들어오는 관계의 정의역, 관계나 속성이면 그 정의역이 원문을 읽을 클래스.
    반환: {"items": [믿지 말 것 이름], "anchors": [클래스 라벨]}
    """
    g = onto.onto
    items, anchors = [], set()
    for item in onto.approval.get("known_limits", {}).get("items", []):
        if cq not in item.get("affected_competency_questions", []):
            continue
        for name in item["class_or_property"]:
            iri = next((s for s in onto.distrusted if onto.graph_name(s) == name.split(":")[-1]
                        or str(s).split("#")[-1] == name.split(":")[-1]), None)
            if iri is None:
                continue
            items.append(onto.graph_name(iri))
            if (iri, RDF.type, OWL.Class) in g:
                anchors |= {onto.graph_name(g.value(r, RDFS.domain)) for r in g.subjects(RDFS.range, iri)}
            elif g.value(iri, RDFS.domain) is not None:
                anchors.add(onto.graph_name(g.value(iri, RDFS.domain)))
    return {"items": sorted(set(items)), "anchors": sorted(anchors - {onto.graph_name(i) for i in onto.distrusted})}


# ===========================================================================
# 문서 검색: 벡터 + BM25 → RRF → Cohere 리랭크(GraphRAG 검색 예제의 search_engine, rrf_merge, rerank 와 같은 방법)
# ===========================================================================
def rrf_merge(lists: list[list[str]], k: int = 60) -> list[str]:
    """여러 순위 목록을 순위만으로 합침(점수 = 합 1 / (k + 순위))."""
    score = {}
    for hits in lists:
        for rank, cid in enumerate(hits, start=1):
            score[cid] = score.get(cid, 0.0) + 1.0 / (k + rank)
    return sorted(score, key=score.get, reverse=True)


def hybrid_search(res, ctx: dict, query: str, doc_filter: dict, size: int = 25, keep: int = 5) -> list[str]:
    """검색엔진에서 벡터와 BM25 로 찾아 RRF 로 합치고 리랭커로 줄 세운 청크 id 상위 keep 개."""
    lists = []
    try:
        ctx["calls"]["cohere"] += 1
        vector = res.embedder.embed_query(query)
        body = {"size": size, "_source": False,
                "query": {"knn": {"embedding": {"vector": vector, "k": size, "filter": doc_filter}}}}
        lists.append([h["_id"] for h in res.os.search(index=res.index, body=body)["hits"]["hits"]])
    except Exception as error:
        ctx["warnings"].append(f"벡터 검색 실패: {str(error)[:80]}")
    tokens = res.tokenizer.tokenize(query)
    body = {"size": size, "_source": False,
            "query": {"bool": {"must": {"match": {"text_tokens": " ".join(tokens)}}, "filter": doc_filter}}}
    lists.append([h["_id"] for h in res.os.search(index=res.index, body=body)["hits"]["hits"]])
    fused = rrf_merge(lists)[:size]
    texts = read_texts(res, ctx, fused)
    try:
        ctx["calls"]["cohere"] += 1
        ranked = res.cohere.rerank(model=res.rerank_model, query=query, documents=[texts[c] for c in fused],
                                   top_n=min(keep, len(fused)))
        return [fused[r.index] for r in ranked.results]
    except Exception as error:
        ctx["warnings"].append(f"리랭크 실패(RRF 순위 그대로): {str(error)[:80]}")
        return fused[:keep]


def read_texts(res, ctx: dict, chunk_ids: list[str]) -> dict:
    """청크 id 로 원문 글과 메타데이터를 검색엔진에서 읽음(요청 안에서 한 번만)."""
    missing = [c for c in dict.fromkeys(chunk_ids) if c not in ctx["texts"]]
    if missing:
        docs = res.os.mget(index=res.index, body={"ids": missing},
                           _source_excludes=["embedding", "text_tokens"])["docs"]
        for doc in docs:
            if doc.get("found"):
                ctx["texts"][doc["_id"]] = doc["_source"].get("text") or ""
                ctx["meta"][doc["_id"]] = doc["_source"]
    return {c: ctx["texts"].get(c, "") for c in chunk_ids}


# ===========================================================================
# 그래프 걷기: 시작 노드에서 relation_steps 의 차례대로 이웃을 모음
# ===========================================================================
def node_props(props: dict) -> dict:
    return {k: v for k, v in props.items() if k not in SYSTEM_PROPS and v not in (None, "", [])}


def walk_graph(res, start_label: str, key: str, values: list[str], steps: list[dict], cap: int = 80) -> dict:
    """시작 노드(라벨과 키 값)에서 걸어 만난 노드와 관계. 반환: {"nodes": {id: {label, props}}, "edges": [...]}."""
    g = res.generation
    rows = res.run(f"MATCH (n:`{start_label}` {{generation: $g}}) WHERE n[$key] IN $values "
                   "RETURN elementId(n) AS id, properties(n) AS p", g=g, key=key, values=values)
    nodes = {r["id"]: {"label": start_label, "props": node_props(r["p"])} for r in rows}
    edges, frontier = [], {start_label: [r["id"] for r in rows]}
    for step in steps:
        ids = frontier.get(step["from"], [])
        if not ids:
            continue
        arrow = f"-[:`{step['rel']}`]->" if step["forward"] else f"<-[:`{step['rel']}`]-"
        rows = res.run(f"MATCH (a){arrow}(b:`{step['to']}` {{generation: $g}}) WHERE elementId(a) IN $ids "
                       f"RETURN elementId(a) AS a, elementId(b) AS b, properties(b) AS p LIMIT {cap}", g=g, ids=ids)
        found = []
        for r in rows:
            nodes.setdefault(r["b"], {"label": step["to"], "props": node_props(r["p"])})
            edges.append({"from": r["a"], "rel": step["rel"], "to": r["b"], "forward": step["forward"]})
            found.append(r["b"])
        frontier[step["to"]] = list(dict.fromkeys(frontier.get(step["to"], []) + found))
    return {"nodes": nodes, "edges": edges}


def source_chunks(res, node_ids: list[str]) -> list[str]:
    """노드가 나온 청크 id(FROM_CHUNK), 노드 순서대로."""
    if not node_ids:
        return []
    rows = res.run("UNWIND range(0, size($ids) - 1) AS i MATCH (n)-[:FROM_CHUNK]->(c:OntoChunk {generation: $g}) "
                   "WHERE elementId(n) = $ids[i] RETURN i, c.chunk_id AS cid ORDER BY i, cid",
                   ids=node_ids, g=res.generation)
    return list(dict.fromkeys(r["cid"] for r in rows))


def chunk_keys(res, onto, chunk_ids: list[str]) -> dict:
    """청크마다 그 청크에서 나온 대표 키(조항 번호, 혜택 항목 키, 상담 번호 등). 키가 하나뿐인 클래스만 셈."""
    keyed = {}
    for cls in onto.onto.subjects(RDF.type, OWL.Class):
        keys = list(onto.onto.objects(cls, onto_pred(onto, "key")))
        if len(keys) == 1:
            keyed[onto.graph_name(cls)] = onto.graph_name(keys[0])
    rows = res.run("MATCH (e:__OntoEntity__ {generation: $g})-[:FROM_CHUNK]->(c:OntoChunk) WHERE c.chunk_id IN $ids "
                   "RETURN c.chunk_id AS cid, [l IN labels(e) WHERE l <> '__OntoEntity__'][0] AS label, "
                   "properties(e) AS p", g=res.generation, ids=chunk_ids)
    out = {}
    for r in rows:
        prop = keyed.get(r["label"])
        if prop and r["p"].get(prop):
            out.setdefault(r["cid"], set()).add(f"{r['label']} {r['p'][prop]}")
    return {k: sorted(v) for k, v in out.items()}


def short_props(props: dict, width: int = 60) -> str:
    """노드 속성을 한 줄로(긴 글은 자름)."""
    parts = []
    for k, v in props.items():
        v = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
        parts.append(f"{k}={v if len(v) <= width else v[:width] + '…'}")
    return "; ".join(parts)


def collect_all(res, onto, choice: dict, focus: list[str], cap: int = 400) -> list[str]:
    """전체 모음: 그 역량 질문의 문서 관계 가운데 한쪽 끝이라도 focus 클래스인 관계를 모두 읽어 출발 노드별 한 줄로."""
    focus = focus or choice["classes"]
    lines = {}
    for name in choice["relations"]:
        iri = next(onto.onto.subjects(onto_pred(onto, "graphName"), Literal(name)), None)
        if iri is None or iri in onto.distrusted:
            continue
        dom, rng = onto.graph_name(onto.onto.value(iri, RDFS.domain)), onto.graph_name(onto.onto.value(iri, RDFS.range))
        if dom not in focus and rng not in focus:
            continue
        rows = res.run(f"MATCH (a:`{dom}` {{generation: $g}})-[:`{name}`]->(b:`{rng}` {{generation: $g}}) "
                       f"RETURN elementId(a) AS id, properties(a) AS a, properties(b) AS b LIMIT {cap}", g=res.generation)
        for r in rows:
            head = lines.setdefault(r["id"], {"head": f"{dom}({short_props(node_props(r['a']), 30)})", "parts": {}})
            head["parts"].setdefault(name, []).append(short_props(node_props(r["b"]), 70))
    return [v["head"] + " | " + " | ".join(f"{k}: {' / '.join(p)}" for k, p in v["parts"].items())
            for v in lines.values()]


def community_summaries(res, labels: list[str], limit: int = 8) -> list[str]:
    """그 클래스의 노드가 많이 든 커뮤니티 요약(제목과 요약)."""
    rows = res.run("MATCH (e:__OntoEntity__ {generation: $g})-[:IN_COMMUNITY]->(c:OntoCommunity {generation: $g}) "
                   "WHERE any(l IN labels(e) WHERE l IN $labels) "
                   "RETURN c.title AS t, c.summary AS s, count(e) AS n ORDER BY n DESC LIMIT $k",
                   g=res.generation, labels=labels, k=limit)
    return [f"{r['t']}: {r['s']}" for r in rows]


def raw_passages(res, ctx: dict, nodes: list[dict], chunk_ids_of: dict, after_lines: int = 2) -> list[str]:
    """알려진 한계 대신 원문 구절: 노드의 글 속성이 나온 줄과 그 뒤 몇 줄(고객의 대답)을 청크 원문에서 잘라 냄."""
    out = []
    for node in nodes:
        text_value = next((v for k, v in node["props"].items() if k.endswith("_text") and isinstance(v, str)), None)
        for cid in chunk_ids_of.get(node["id"], []):
            lines = read_texts(res, ctx, [cid])[cid].splitlines()
            hit = next((i for i, line in enumerate(lines) if text_value and text_value[:20] in line), None)
            if hit is not None:
                meta = ctx["meta"].get(cid, {})
                out.append(f"[{meta.get('record_id') or meta.get('chroma_id')}] " + " / ".join(lines[hit:hit + 1 + after_lines]))
                break
    return list(dict.fromkeys(out))


# ===========================================================================
# RDB: 앱 조회 계정, 읽기 전용 트랜잭션, 세션 조건, 줄 수와 시간 제한
# ===========================================================================
def run_select(connect, sql: str, session: dict, limit: int, timeout_ms: int) -> tuple[list[str], list[list]]:
    """걸러 낸 조회문을 줄 수 제한으로 감싸 실행함. 트랜잭션은 늘 되돌림(쓰기가 남지 않음)."""
    wrapped = f"SELECT * FROM ({sql.strip().rstrip(';')}) AS q LIMIT {int(limit)}"
    conn = connect()
    try:
        conn.read_only = True  # 이 연결의 트랜잭션은 읽기 전용(psycopg 3: autocommit 이 아닐 때 적용)
        for name, value in session.items():
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))  # 이 트랜잭션 안에서만 유효
        conn.execute("SELECT set_config('statement_timeout', %s, true)", (str(timeout_ms),))
        cur = conn.execute(wrapped)
        cols = [d.name for d in cur.description]
        rows = [[str(v) if v is not None else None for v in row] for row in cur.fetchall()]
        return cols, rows
    finally:
        conn.rollback()
        conn.close()


# ===========================================================================
# 답 확인과 평가 판정
# ===========================================================================
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> set:
    out = set()
    for raw in NUMBER.findall(text or ""):
        try:
            out.add(Decimal(raw.replace(",", "")).normalize())
        except InvalidOperation:
            pass
    return out


def verify_answer(answer: dict, evidence: dict) -> list[str]:
    """문장마다 인용이 있고, 인용한 근거가 있으며, 문장의 숫자가 인용한 근거 글에 있는지 봄. 반환: 문제 목록."""
    problems = []
    for i, sent in enumerate(answer["sentences"], start=1):
        cites = [c for c in sent["citations"] if c in evidence]
        if not cites:
            problems.append(f"{i}번 문장에 있는 근거 id 인용이 없음")
            continue
        missing = numbers_in(sent["text"]) - numbers_in(" ".join(evidence[c]["text"] for c in cites))
        if missing:
            problems.append(f"{i}번 문장의 숫자 {', '.join(format(n, 'f') for n in sorted(missing))} 가 인용한 근거에 없음")
    return problems


def key_facts(text: str, card_names: list[str]) -> dict:
    """평가 정답의 핵심 사실: 숫자(날짜는 연, 월, 일로 나눔), 조항 번호, 카드 이름, 상담 번호."""
    clauses = {re.sub(r"\s+", "", c) for c in re.findall(r"제\s*\d+\s*조(?:\s*의\s*\d+)?", text)}
    records = set(re.findall(r"C-\d{8}-\d{3}", text))
    plain = re.sub(r"C-\d{8}-\d{3}|제\s*\d+\s*조(?:\s*의\s*\d+)?|D2-C\d{3}(?:-B\d{2})?|M-\d{4}", " ", text)
    nums = numbers_in(re.sub(r"(\d{4})-(\d{2})(?:-(\d{2}))?", lambda m: " ".join(x for x in m.groups() if x), plain))
    names = {n for n in sorted(card_names, key=len, reverse=True) if n in text}
    names = {n for n in names if not any(n != o and n in o for o in names)}
    return {"numbers": nums, "clauses": clauses, "records": records, "names": names}


def grade(item: dict, result: dict, card_names: list[str]) -> dict:
    """평가 판정. 답 없음 문항은 '확인 필요'면 맞음. 나머지는 정답의 핵심 사실이 답에 든 비율로 봄."""
    answer = result.get("answer_text", "")
    if not item["answerable"]:
        ok = result.get("status") == "확인 필요"
        return {"auto": "맞음" if ok else "틀림", "facts_total": 0, "facts_hit": 0, "missing": [],
                "method": "답 없음 문항: 상태가 '확인 필요'인지"}
    if result.get("status") != "답변":
        return {"auto": "틀림", "facts_total": 0, "facts_hit": 0, "missing": ["답하지 않음"], "method": "상태"}
    want = key_facts(item["ground_truth"], card_names)
    got = key_facts(answer, card_names)
    flat = re.sub(r"\s+", "", answer)
    missing = [format(n, "f") for n in want["numbers"] - got["numbers"]]
    missing += [c for c in want["clauses"] - got["clauses"]] + [r for r in want["records"] if r not in answer]
    missing += [n for n in want["names"] if re.sub(r"\s+", "", n) not in flat]
    total = len(want["numbers"]) + len(want["clauses"]) + len(want["records"]) + len(want["names"])
    hit = total - len(missing)
    if total < 2:
        verdict = "사람 판정"
    else:
        verdict = "맞음" if hit / total >= 0.8 else ("일부" if hit / total >= 0.4 else "틀림")
    return {"auto": verdict, "facts_total": total, "facts_hit": hit, "missing": sorted(missing),
            "method": "정답의 숫자, 날짜, 조항, 상담 번호, 카드 이름이 답에 든 비율(0.8 이상 맞음, 0.4 이상 일부)"}
