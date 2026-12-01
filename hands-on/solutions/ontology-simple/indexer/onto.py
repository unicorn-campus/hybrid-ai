"""온톨로지(Turtle) 읽기 도구. 인덱서(index_drug.py)가 쓰는 함수만 모음.

온톨로지 파일에 적힌 규칙을 코드가 읽어 실행하므로, 규칙을 바꾸려면 코드가 아니라 ttl/ 파일을 고침.
"""
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from rdflib import OWL, RDF, RDFS, SKOS, Graph, Literal, Namespace, URIRef

DRUG = Namespace("https://safe-drug.example/ontology#")
SH = Namespace("http://www.w3.org/ns/shacl#")
LLM_FILL = "LLM 추출"  # drug:fill 값 가운데 LLM 이 채우는 것. 나머지는 채우기 단계가 채움


@dataclass
class Onto:
    drug: Graph    # ttl/drug.ttl: 클래스, 관계, 속성, 코드 목록
    shapes: Graph  # ttl/shapes/drug_guide.ttl: 문서 Shape
    checks: Graph  # ttl/shapes/checks.ttl: 검사 규칙
    maps: Graph    # ttl/maps/*.ttl: 매핑표 3개
    ttl_dir: Path


def load_ontology(ttl_dir: Path) -> Onto:
    """Turtle 파일을 읽어 그래프 4개로 나눠 둠(rdb.ttl 은 검색기용이라 읽지 않음)."""
    def parse(*files) -> Graph:
        g = Graph()
        for f in files:
            g.parse(ttl_dir / f, format="turtle")
        return g
    maps = sorted(p.relative_to(ttl_dir) for p in (ttl_dir / "maps").glob("*.ttl"))
    return Onto(parse("drug.ttl"), parse("shapes/drug_guide.ttl"), parse("shapes/checks.ttl"), parse(*maps), ttl_dir)


def _one(g: Graph, s, p):
    return g.value(s, p)


def graph_name(onto: Onto, uri) -> str:
    """drug:graphName 에 적힌 그래프용 이름(클래스는 라벨, 관계는 관계 유형, 속성은 속성 이름)."""
    return str(_one(onto.drug, uri, DRUG.graphName))


# ---------------------------------------------------------------------------
# 클래스와 Shape
# ---------------------------------------------------------------------------
def read_classes(onto: Onto) -> dict:
    """그래프에 두는 클래스(drug:inGraph true, 인덱서 기본 낱말 제외)를 라벨별로 읽음. 키, 대표 이름 단계, Define 글 포함."""
    classes = {}
    for uri in onto.drug.subjects(DRUG.inGraph, Literal(True)):
        if (uri, RDF.type, OWL.Class) not in onto.drug or (uri, DRUG.lexical, None) in onto.drug:
            continue
        steps = _one(onto.drug, uri, DRUG.nameSteps)
        classes[graph_name(onto, uri)] = {
            "uri": uri,
            "key": graph_name(onto, _one(onto.drug, uri, DRUG.key)),
            "steps": json.loads(steps) if steps else [],
            "comment": str(_one(onto.drug, uri, RDFS.comment)),
            "includes": str(_one(onto.drug, uri, DRUG.scopeIncludes) or ""),
            "excludes": str(_one(onto.drug, uri, DRUG.scopeExcludes) or ""),
            "code_list": _one(onto.drug, uri, DRUG.codeList),
        }
    return classes


def read_shapes(onto: Onto) -> dict:
    """문서 Shape 를 클래스 라벨별로 읽음. 속성마다 채우는 방법(drug:fill), 매핑표, LLM 지시(sh:description)를 담음."""
    shapes = {}
    for shape in onto.shapes.subjects(RDF.type, SH.NodeShape):
        label = graph_name(onto, _one(onto.shapes, shape, SH.targetClass))
        props = []
        for node in sorted(onto.shapes.objects(shape, SH.property), key=lambda n: int(_one(onto.shapes, n, SH.order))):
            g, path = onto.shapes, _one(onto.shapes, node, SH.path)
            target = _one(g, node, SH["class"])
            props.append({
                "name": graph_name(onto, path),
                "kind": "link" if target else "value",
                "target": graph_name(onto, target) if target else None,
                "fill": str(_one(g, node, DRUG.fill)),
                "description": str(_one(g, node, SH.description) or ""),
                "table": _one(g, node, DRUG.fillTable),
                "longest_first": _one(g, node, DRUG.matchOrder) is not None,
                "prune": _one(g, node, DRUG.pruneIfMissing) is not None, "key": _one(g, node, DRUG.keyOrder) is not None,
            })
        shapes[label] = {"props": props, "key_fill": next((p["fill"] for p in props if p["key"]), "")}  # 노드를 만드는 원천
    return shapes


def build_extract_schema(onto: Onto, classes: dict, shapes: dict) -> dict:
    """Extract 지시. LLM 추출 속성이 있는 클래스만 neo4j-graphrag GraphSchema(dict)로 만듦.

    클래스 설명(Define: 해당 범위, 비해당 범위)과 속성 설명(sh:description)이 LLM 이 읽는 지시가 됨.
    값이 빠지면 노드를 지우는 속성(drug:pruneIfMissing)은 EXISTENCE 제약이 되어 가지치기가 씀.
    """
    node_types, constraints = [], []
    for label, shape in shapes.items():
        llm_props = [p for p in shape["props"] if p["fill"] == LLM_FILL]
        if not llm_props:
            continue
        c = classes[label]
        text = f"{c['comment']} 해당: {c['includes']} 비해당: {c['excludes']}"
        node_types.append({"label": label, "description": text, "additional_properties": False,
                           "properties": [{"name": p["name"], "type": "STRING", "description": p["description"]}
                                          for p in llm_props]})
        constraints += [{"type": "EXISTENCE", "node_type": label, "property_names": [p["name"]]}
                        for p in llm_props if p["prune"]]
    return {"node_types": node_types, "relationship_types": [], "patterns": [], "constraints": constraints,
            "additional_node_types": False, "additional_relationship_types": False, "additional_patterns": False}


# ---------------------------------------------------------------------------
# 코드 목록과 매핑표
# ---------------------------------------------------------------------------
def code_list(onto: Onto, scheme) -> list[str]:
    """코드 목록(skos:ConceptScheme)의 코드값(skos:notation)을 적힌 차례대로 모음."""
    return [str(_one(onto.drug, c, SKOS.notation)) for c in onto.drug.subjects(SKOS.inScheme, scheme)]


def approved_rows(onto: Onto, table) -> list[tuple[str, str]]:
    """매핑표에서 approved 행만 (fromValue, toValue) 로 모음. toValue 가 코드값이면 skos:notation 으로 바꿈."""
    rows = []
    for row in onto.maps.objects(table, DRUG.row):
        if str(_one(onto.maps, row, DRUG.rowStatus)) != "approved":
            continue
        to = _one(onto.maps, row, DRUG.toValue)
        to = _one(onto.drug, to, SKOS.notation) if isinstance(to, URIRef) else to
        rows.append((str(_one(onto.maps, row, DRUG.fromValue)), str(to)))
    return rows


def find_words(text: str, rows: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """매핑표의 fromValue 를 text 안에서 긴 이름부터 부분 일치로 찾음. 찾은 글자는 지워 다시 쓰지 않음.

    예) '아세트아미노펜 과립' 이 먼저 찾아지면 그 안의 '아세트아미노펜' 은 다시 찾지 않음.
    """
    found = []
    for word, to in sorted(rows, key=lambda r: -len(r[0])):
        if word in text:
            found.append((word, to))
            text = text.replace(word, "\0" * len(word))
    return found


def run_name_steps(onto: Onto, steps: list, value: str) -> str:
    """drug:nameSteps(JSON 목록)를 앞에서부터 차례로 적용해 대표 이름을 만듦(동일 규칙)."""
    for step in steps:
        if step == "nfc":
            value = unicodedata.normalize("NFC", value)
        elif step == "strip":
            value = value.strip()
        elif step == "collapse_spaces":
            value = re.sub(r"\s+", " ", value)
        elif isinstance(step, list) and step[0] == "table_map":  # approved 행이 있으면 짝지은 값으로, 없으면 그대로
            one = Graph().parse(onto.ttl_dir / step[1], format="turtle")  # 매핑표 파일 하나에 표 하나
            table = next(one.subjects(RDF.type, DRUG.MatchTable))
            value = dict(approved_rows(Onto(onto.drug, onto.shapes, onto.checks, one, onto.ttl_dir), table)).get(value, value)
        else:
            raise ValueError(f"모르는 대표 이름 단계: {step}")
    return value


# ---------------------------------------------------------------------------
# 검사 규칙
# ---------------------------------------------------------------------------
def graph_check_shapes(onto: Onto) -> Graph:
    """checks.ttl 에서 drug:checkScope 가 '그래프' 인 Shape 만 골라 새 그래프에 담음('DB와 그래프'는 설계 검사용)."""
    picked = Graph()
    for shape in onto.checks.subjects(DRUG.checkScope, Literal("그래프")):
        picked += onto.checks.cbd(shape)  # Shape 와 그 안의 sh:property 묶음까지 복사
    return picked


def property_uris(onto: Onto) -> dict:
    """그래프 이름 -> 속성이나 관계의 주소. 검사용 RDF 를 만들 때 씀."""
    return {str(n): s for s, n in onto.drug.subject_objects(DRUG.graphName)
            if (s, RDF.type, OWL.DatatypeProperty) in onto.drug
            or (s, RDF.type, OWL.ObjectProperty) in onto.drug}


# ---------------------------------------------------------------------------
# 동의어와 상위 개념(SKOS)
# ---------------------------------------------------------------------------
def label_rows(onto: Onto, scheme) -> list[tuple[str, str]]:
    """코드 목록 개념의 모든 이름(prefLabel, altLabel)을 (이름, 대표 이름) 으로 모음. 매핑표의 행과 같은 꼴."""
    rows = []
    for c in onto.drug.subjects(SKOS.inScheme, scheme):
        pref = str(_one(onto.drug, c, SKOS.prefLabel))
        rows += [(str(n), pref) for n in [*onto.drug.objects(c, SKOS.prefLabel), *onto.drug.objects(c, SKOS.altLabel)]]
    return rows


def lookup_rows(onto: Onto, table) -> list[tuple[str, str]]:
    """drug:fillTable 이 매핑표면 approved 행을, 코드 목록이면 개념의 이름을 돌려줌."""
    return label_rows(onto, table) if (table, RDF.type, SKOS.ConceptScheme) in onto.drug else approved_rows(onto, table)


def narrower_labels(onto: Onto, pref: str) -> list[str]:
    """대표 이름이 pref 인 개념과 그 아래(skos:broader 를 거꾸로 따라간) 모든 개념의 대표 이름(상위 개념 펼치기)."""
    top = [c for c in onto.drug.subjects(SKOS.prefLabel, None) if str(_one(onto.drug, c, SKOS.prefLabel)) == pref]
    seen, stack = [], top
    while stack:
        c = stack.pop()
        if c not in seen:
            seen.append(c)
            stack += list(onto.drug.subjects(SKOS.broader, c))
    return [str(_one(onto.drug, c, SKOS.prefLabel)) for c in seen]


def crossing(onto: Onto, cp_id: str) -> dict:
    """연결 지점(drug:CrossingPoint) 하나의 주석 속성을 {낱말 이름: 값} 으로 읽음. 값이 여럿이면 목록. 예) crossing(onto, "CP-02")["matchTable"]."""
    cp = DRUG[cp_id]
    out = {"label": str(_one(onto.drug, cp, RDFS.label))}
    for p in sorted(set(onto.drug.predicates(cp))):
        if str(p).startswith(str(DRUG)):
            vals = sorted(o if isinstance(o, URIRef) else str(o) for o in onto.drug.objects(cp, p))
            out[str(p)[len(str(DRUG)):]] = vals[0] if len(vals) == 1 else vals  # 예) competencyQuestion ["CQ-01", "CQ-02"]
    return out


def place(onto: Onto, value) -> str:
    """연결 지점의 자리(fromPlace, toPlace)를 실제 이름으로 바꿈. 속성이면 그래프 이름(drug:graphName), 글자면 '표.칸' 그대로."""
    return graph_name(onto, value) if isinstance(value, URIRef) else str(value)
