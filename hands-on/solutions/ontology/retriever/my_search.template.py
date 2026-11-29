"""온톨로지 검색 실습: 승인된 온톨로지를 읽어 질문의 길을 정하는 핵심 8함수(빈칸 10곳). 강사가 주는 뼈대 파일.

빈칸(raise NotImplementedError 자리)만 채우면 됨. 답은 my_search.answer.py 와 core_search.py 의 같은 이름 함수에 있음.
실행: ../.venv/Scripts/python.exe search_onto.py --qid Q30 --mine   (my_search.py 가 없으면 뼈대를 복사해 만듦)
확인: ../.venv/Scripts/python.exe selftest_search.py --file my_search.py   (LLM 과 DB 없이 강사 답과 견줌)

onto 는 인덱서의 core_onto.Ontology(승인본 Turtle 을 읽은 것)임.
  onto.onto            card.ttl 그래프(rdflib)          onto.files["shapes/rdb.ttl"]  RDB 조회 매핑 Shape
  onto.graph_name(iri) 그래프에서 쓰는 이름(card:graphName)   onto.label(iri)  한국어 이름(rdfs:label)
  onto.tables          승인된 맞추기 표 {표 IRI: {"pairs": {문서 값: 짝지은 값}}}
  onto.distrusted      알려진 한계로 믿지 않는 IRI 모음   onto.approval  schema/approval.json
"""

import hashlib
import re

from rdflib import Literal
from rdflib.namespace import OWL, RDF, RDFS

from core_onto import SH, apply_name_steps
from core_search import FORBIDDEN_SQL, RULE_FORM, SQL_WORDS, class_of_property, onto_pred as card_iri


def card(onto, name):
    return card_iri(onto, name)  # card: 이름공간의 IRI. 예: card(onto, "matchKind")


# ---------------------------------------------------------------------------
# 1. 역량 질문마다 쓰이는 클래스, 관계, 연결 지점 모으기 — 빈칸 1, 2
# ---------------------------------------------------------------------------
def cq_choices(onto, cq_paths: dict) -> list[dict]:
    """질문을 보낼 길의 보기 목록. cq_paths 는 competency_questions.md 의 {CQ: {"question", "path"}}."""
    g = onto.onto
    choices = []
    for cq, row in cq_paths.items():
        # 빈칸 1: 이 역량 질문을 card:competencyQuestion 으로 단 주어를 모두 모음
        raise NotImplementedError("빈칸 1을 채울 것")  # users = ...
        # 빈칸 2: 주어의 유형(rdf:type)으로 클래스, 관계, 연결 지점을 나눔
        raise NotImplementedError("빈칸 2를 채울 것")  # classes, relations, points = ...
        choices.append({"cq": cq, "question": row["question"], "path": row["path"],
                        "classes": classes, "relations": relations, "points": points})
    return choices


# ---------------------------------------------------------------------------
# 2. 연결 지점 읽기 — 빈칸 3
# ---------------------------------------------------------------------------
def crossing_points(onto, cq: str) -> list[dict]:
    """그 역량 질문의 연결 지점. 출발 자리와 도착 자리는 속성의 그래프 이름으로 줌."""
    g = onto.onto
    points = []
    for cp in g.subjects(RDF.type, card(onto, "CrossingPoint")):
        if Literal(cq) not in set(g.objects(cp, card(onto, "competencyQuestion"))):
            continue
        # 빈칸 3: 연결 지점의 식별 규칙. Turtle 에서 규칙의 종류(값 같음, 변환 규칙, 맞추기 표)를 읽어 kind 에 받음
        #         이 값에 따라 한 원천의 키를 다른 원천의 키로 바꾸는 방법이 달라짐(아래 cross)
        raise NotImplementedError("빈칸 3을 채울 것")  # kind = ...
        table = g.value(cp, card(onto, "matchTable"))
        points.append({"id": str(cp).split("#")[-1], "kind": kind,
                       "from_source": str(g.value(cp, card(onto, "fromSource"))),
                       "to_source": str(g.value(cp, card(onto, "toSource"))),
                       "from_place": onto.graph_name(g.value(cp, card(onto, "fromPlace"))),
                       "to_place": onto.graph_name(g.value(cp, card(onto, "toPlace"))),
                       "rule": str(g.value(cp, card(onto, "rule")) or ""), "table": str(table) if table else None})
    return sorted(points, key=lambda p: p["id"])


# ---------------------------------------------------------------------------
# 3. 한 원천의 키를 다른 원천의 키로 바꾸기 — 빈칸 4, 5
# ---------------------------------------------------------------------------
def cross(onto, point: dict, value: str):
    """연결 지점의 식별 규칙대로 출발 키 값을 도착 키 값으로 바꿈. 못 바꾸면 None."""
    if point["kind"] == "값 같음":
        return value
    if point["kind"] == "변환 규칙":
        m = RULE_FORM.search(point["rule"])  # card:rule 의 '"접두어" + 해시(키).hexdigest()[:n]'
        if not m:
            return None
        # 빈칸 4: 식에서 읽은 해시 함수로 키를 해시하고 앞 n자리에 접두어를 붙임(예: 회원 키 → 상담 쪽 회원 표시)
        raise NotImplementedError("빈칸 4를 채울 것")  # m.group("fn"), m.group("prefix"), m.group("n")
    if point["kind"] == "맞추기 표":
        label = class_of_property(onto, point["from_place"])
        _, steps = onto.name_rule(label) if label else (None, [])
        # 빈칸 5: 출발 클래스의 대표 이름 단계(표 찾기 단계는 빼고)로 이름을 고른 뒤, 승인된 표 줄에서 글자 전체가 같은 값만
        raise NotImplementedError("빈칸 5를 채울 것")  # apply_name_steps(...), onto.tables[...]
    return None


# ---------------------------------------------------------------------------
# 4. 조회 매핑에서 쓸 수 있는 뷰와 열 읽기 — 빈칸 6
# ---------------------------------------------------------------------------
def allowed_columns(onto, classes: list[str]) -> dict:
    """그 클래스들의 RDB Shape(shapes/rdb.ttl)에 적힌 card:view 와 card:column 을 {뷰: {열: 설명}} 으로."""
    g = onto.files["shapes/rdb.ttl"]
    out = {}
    for shape in g.subjects(RDF.type, SH.NodeShape):
        if onto.graph_name(g.value(shape, SH.targetClass)) not in classes:
            continue
        primary = g.value(shape, card(onto, "primaryView"))
        for ps in g.objects(shape, SH.property):
            # 빈칸 6: 속성마다 업무 뷰와 결과 열을 읽음. 대표 뷰 밖에 있는 키(내부 뷰의 키)는 조회에 쓰지 않음
            raise NotImplementedError("빈칸 6을 채울 것")  # view, column = ... / 대표 뷰 밖의 키면 continue
            if view is not None and column is not None:
                path, datatype = g.value(ps, SH.path), g.value(ps, SH.datatype)
                kind = f", {str(datatype).split('#')[-1]}" if datatype is not None else ""
                out.setdefault(str(view), {})[str(column)] = f"{onto.label(path)}({onto.graph_name(path)}{kind})"
    return out


# ---------------------------------------------------------------------------
# 5. 조회문 걸러 내기와 만들기 — 빈칸 7, 8
# ---------------------------------------------------------------------------
def check_sql(sql: str, allowed: dict) -> str | None:
    """조회문이 안전한지 봄. 문제가 있으면 까닭, 없으면 None. allowed 는 allowed_columns 의 결과."""
    text = sql.strip().rstrip(";").strip()
    if ";" in text or "--" in text or "/*" in text:
        return "문장 하나만 쓰고 주석을 넣지 않아야 함"
    if not re.match(r"(?is)^select\b", text):
        return "SELECT 로 시작하는 조회만 허용함"
    if FORBIDDEN_SQL.search(text):
        return "쓰기, 설정 바꾸기, 서버 함수는 허용하지 않음"
    body = re.sub(r"'[^']*'", " ", text)
    if "*" in re.sub(r"(?i)count\s*\(\s*\*\s*\)", " ", body):
        return "* 대신 조회 매핑에 있는 열 이름을 적어야 함"
    tables = re.findall(r"(?i)\b(?:from|join)\s+([A-Za-z_][\w.]*)", body)
    # 빈칸 7: FROM, JOIN 뒤의 뷰가 모두 조회 매핑(allowed)에 있어야 함
    raise NotImplementedError("빈칸 7을 채울 것")  # bad_views = ...
    if not tables or bad_views:
        return f"조회 매핑에 없는 뷰: {', '.join(bad_views) or '(뷰 없음)'}"
    aliases = set(re.findall(r"(?i)\bas\s+([A-Za-z_]\w*)", body))
    aliases |= set(re.findall(r"(?i)\b(?:from|join)\s+[A-Za-z_][\w.]*\s+(?!on\b|where\b|join\b|group\b|order\b|"
                              r"limit\b|left\b|inner\b)([A-Za-z_]\w*)", body))
    names = set(re.findall(r"[A-Za-z_]\w*", re.sub(r"(?i)\b(?:from|join)\s+[A-Za-z_][\w.]*", " ", body)))
    # 빈칸 8: 남은 이름 가운데 SQL 낱말도, 별칭도, 쓴 뷰의 매핑 열도 아닌 것이 있으면 거름
    raise NotImplementedError("빈칸 8을 채울 것")  # columns = ..., bad = ...
    return f"조회 매핑에 없는 열: {', '.join(bad)}" if bad else None


def build_select(view: str, columns: list[str], limit: int) -> str:
    """뷰 하나에서 열 몇 개를 읽는 조회문(줄 수 제한 포함). 연결 지점의 키를 RDB 에서 읽을 때 씀."""
    return f"SELECT {', '.join(columns)} FROM {view} LIMIT {int(limit)}"


# ---------------------------------------------------------------------------
# 6. 클래스와 관계로 그래프 길 찾기 — 빈칸 9
# ---------------------------------------------------------------------------
def relation_steps(onto, choice: dict, start: str, max_depth: int = 3) -> list[dict]:
    """시작 클래스에서 그 역량 질문의 관계만 따라 걸을 차례. 문서에서 온 관계만 씀(RDB 관계는 그래프에 없음)."""
    g = onto.onto
    rels = []
    for name in choice["relations"]:
        iri = next(g.subjects(card(onto, "graphName"), Literal(name)), None)
        sources = {str(x) for x in g.objects(iri, card(onto, "source"))} if iri is not None else set()
        if iri is None or iri in onto.distrusted or not any(s.startswith("문서:") for s in sources):
            continue
        rels.append((name, onto.graph_name(g.value(iri, RDFS.domain)), onto.graph_name(g.value(iri, RDFS.range))))
    steps, seen, frontier = [], {start}, [start]
    for _ in range(max_depth):
        nxt = []
        for here in frontier:
            for name, dom, rng in rels:
                # 빈칸 9: 지금 클래스가 관계의 정의역이면 정방향, 치역이면 거꾸로 걸음. 처음 만나는 클래스만 다음 차례로
                raise NotImplementedError("빈칸 9를 채울 것")  # 정방향, 거꾸로 두 경우를 steps 에 넣음
                if dom == rng == here:  # 같은 클래스끼리 잇는 관계(예: 앞 상담에서 이어짐)
                    steps.append({"rel": name, "from": dom, "to": rng, "forward": True})
        frontier = nxt
    return steps


# ---------------------------------------------------------------------------
# 7. 알려진 한계 다루기 — 빈칸 10
# ---------------------------------------------------------------------------
def known_limit_anchors(onto, cq: str) -> dict:
    """그 역량 질문에 걸린 알려진 한계와, 그 값 대신 원문을 읽을 클래스(그래프에 남아 있는 쪽)."""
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
            # 빈칸 10: 클래스면 그 클래스로 들어오는 관계(rdfs:range)의 정의역, 관계나 속성이면 그 정의역이 원문을 읽을 곳
            raise NotImplementedError("빈칸 10을 채울 것")  # anchors 에 클래스 라벨을 더함
    return {"items": sorted(set(items)), "anchors": sorted(anchors - {onto.graph_name(i) for i in onto.distrusted})}
