"""온톨로지 인덱싱의 강사 코드: 승인된 온톨로지(Turtle)를 읽어 문서를 지식 그래프로 만드는 단계 모음.

값을 코드에 박지 않음. 클래스 이름, 속성 이름, 채우는 방법, 규칙 식, 맞추기 표, 대표 이름 단계, 검사 조건은
모두 ttl/(card.ttl, shapes/, maps/)과 schema/(approval.json, doc/{doc}/unit_text_rules.json)에서 읽음.

이 파일이 맡는 일
  Ontology            Turtle 읽기, 알려진 한계 빼기(approval.json 의 do_not_trust), 승인된 맞추기 표 줄만 쓰기
  make_units          분할 규칙(unit_text_rules.json)으로 청크를 추출 청크로 나눔
  extract_unit        LLM 추출(Groq, neo4j-graphrag LLMEntityRelationExtractor). 형식 오류는 두 번까지 다시 부름
  process_unit        한 추출 청크에 대해 채우기 → 가지치기를 차례로 부름
  merge_doc, merge_all 대표 이름 규칙으로 같은 대상을 한 노드로 모음
  to_rdf, count_violations  검사 틀(SHACL)에 넣을 RDF를 만들고 위반을 셈

교육생 실습의 온톨로지 핵심 5단계(아래 「핵심 5단계」 절)도 이 파일에 강사 답이 있음.
교육생은 같은 이름, 같은 인자의 함수를 my_onto.py에 채우고 index_onto.py를 --mine으로 실행함.
  1단계 build_doc_schema     Turtle 의 Shape 에서 문서 스키마 만들기
  2단계 fill_unit, fill_value, fill_nodes_of  채우는 방법(card:fill)대로 값 채우기
  3단계 make_prune_constraints, prune_graph   걸러내기(card:pruneIfMissing → EXISTENCE → GraphPruning)
  4단계 merge_key            대표 이름 규칙(card:nameSteps)과 키(card:keyOrder)로 같은 대상 합치기
  5단계 check_doc            검사 틀(문서 종류의 Shape 와 checks.ttl)로 검사하기
"""

import asyncio
import hashlib
import json
import re
import threading
import time
import unicodedata
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyshacl
from neo4j_graphrag.components.graph_pruning import GraphPruning
from neo4j_graphrag.components.schema import GraphSchema
from neo4j_graphrag.components.types import Neo4jGraph
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, SKOS, XSD

SH = Namespace("http://www.w3.org/ns/shacl#")
CARD = Namespace("https://hanbit-card.example/ontology#")
NON_DOC_SHAPES = {"rdb", "checks"}  # 문서 종류가 아닌 Shape 파일(RDB 조회 결과용, 검사 조건)
LLM_FILL = "LLM 추출"  # card:fill 값 가운데 LLM 이 채우는 것. 그 밖(메타데이터, 맞추기 표)은 채우는 단계가 채움
XSD_TO_NEO4J = {XSD.string: "STRING", XSD.integer: "INTEGER", XSD.decimal: "FLOAT", XSD.boolean: "BOOLEAN",
                XSD.date: "DATE", XSD.gYearMonth: "STRING"}
FILL_PREFIX = {"메타데이터": "[메타데이터로 채움, 추출하지 않음] ", "맞추기 표": "[맞추기 표로 채움, 추출하지 않음] "}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def present(value) -> bool:
    """값이 있는지(None, 빈 글, 빈 목록이 아님)."""
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return True


# ---------------------------------------------------------------------------
# 대표 이름 단계(card:nameSteps)
# ---------------------------------------------------------------------------
NAME_OPS = {"nfc", "strip", "collapse_spaces", "remove_spaces"}
NAME_OPS_ARG = {"strip_prefix", "strip_suffix", "table_exact"}


def parse_name_steps(text: str) -> list:
    """card:nameSteps 의 JSON 목록을 읽고 단계 이름을 검사함. 모르는 단계면 ValueError."""
    steps = json.loads(text)
    for step in steps:
        ok = step in NAME_OPS if isinstance(step, str) else (
            isinstance(step, list) and len(step) == 2 and step[0] in NAME_OPS_ARG)
        if not ok:
            raise ValueError(f"모르는 대표 이름 단계: {step}")
    return steps


def apply_name_steps(steps: list, value: str, tables: dict | None = None):
    """대표 이름 단계를 앞에서부터 차례로 적용함. table_exact 는 표에 글자 전체가 같은 이름이 없으면 None."""
    v = value
    for step in steps:
        op, arg = (step, None) if isinstance(step, str) else step
        if op == "nfc":
            v = unicodedata.normalize("NFC", v)
        elif op == "strip":
            v = v.strip()
        elif op == "collapse_spaces":
            v = re.sub(r"\s+", " ", v)
        elif op == "remove_spaces":
            v = re.sub(r"\s+", "", v)
        elif op == "strip_prefix" and v.startswith(arg):
            v = v[len(arg):]
        elif op == "strip_suffix" and v.endswith(arg):
            v = v[: -len(arg)]
        elif op == "table_exact" and tables is not None and arg in tables and v not in tables[arg]:
            return None
    return v


# ---------------------------------------------------------------------------
# 온톨로지 읽기
# ---------------------------------------------------------------------------
class Ontology:
    """승인된 Turtle 묶음과 실행 계약(schema/)을 읽어 인덱서가 쓰는 꼴로 바꿈.

    files: {"card.ttl": Graph, "shapes/consult_log.ttl": Graph, "maps/card_name.ttl": Graph, ...}
    """

    def __init__(self, ttl_dir: Path, schema_dir: Path) -> None:
        self.ttl_dir, self.schema_dir = Path(ttl_dir), Path(schema_dir)
        rels = ["card.ttl"] + sorted(p.relative_to(self.ttl_dir).as_posix()
                                     for folder in ("shapes", "maps") for p in (self.ttl_dir / folder).glob("*.ttl"))
        self.files = {}
        self.sha256 = {}
        for rel in rels:
            raw = (self.ttl_dir / rel).read_bytes()
            self.sha256["ttl/" + rel] = hashlib.sha256(raw).hexdigest()
            self.files[rel] = Graph().parse(data=raw.decode("utf-8"), format="turtle")
        self.onto = self.files["card.ttl"]
        approval_path = self.schema_dir / "approval.json"
        self.sha256["schema/approval.json"] = hashlib.sha256(approval_path.read_bytes()).hexdigest()
        self.approval = json.loads(approval_path.read_text(encoding="utf-8"))
        self.distrusted = self._resolve_known_limits()
        self.tables, self.table_rows_skipped = self._load_tables()
        self._rules: dict[str, dict] = {}
        self._shapes: dict[str, list[dict]] = {}

    # ---- 이름과 설명 ----
    def graph_name(self, iri) -> str:
        value = self.onto.value(iri, CARD.graphName)
        return str(value) if value is not None else str(iri).split("#")[-1]

    def _text(self, iri, prop) -> str:
        for value in self.onto.objects(iri, prop):
            if isinstance(value, Literal) and value.language in ("ko", None):
                return str(value)
        return ""

    def label(self, iri) -> str:
        return self._text(iri, RDFS.label) or self.graph_name(iri)

    def comment(self, iri) -> str:
        return self._text(iri, RDFS.comment)

    def class_of(self, label: str):
        for cls in self.onto.subjects(RDF.type, OWL.Class):
            if self.graph_name(cls) == label:
                return cls
        return None

    # ---- 알려진 한계(믿지 말 것) ----
    def _resolve_known_limits(self) -> set:
        """approval.json 의 known_limits.do_not_trust 목록을 IRI 로 바꿈. 'card:X' 의 X 는 IRI 끝 이름이나 graphName."""
        names = [str(x).split(":", 1)[-1] for x in self.approval.get("known_limits", {}).get("do_not_trust", [])]
        found = set()
        for name in names:
            hits = {s for s in self.onto.subjects() if isinstance(s, URIRef)
                    and (str(s) == str(CARD[name]) or str(self.onto.value(s, CARD.graphName)) == name)}
            if not hits:
                raise SystemExit(f"approval.json 의 믿지 말 것 항목 {name} 을 card.ttl 에서 찾지 못함")
            found |= hits
        return found

    def distrusted_names(self) -> list[str]:
        return sorted(self.graph_name(i) for i in self.distrusted)

    # ---- 맞추기 표(승인된 줄만) ----
    def _load_tables(self) -> tuple[dict, Counter]:
        tables, skipped = {}, Counter()
        for rel, g in self.files.items():
            if not rel.startswith("maps/"):
                continue
            for table in g.subjects(RDF.type, CARD.MatchTable):
                pairs = {}
                for row in g.objects(table, CARD.row):
                    if str(g.value(row, CARD.rowStatus)) != "approved":  # 승인되지 않은 줄은 쓰지 않음
                        skipped[str(table).split("#")[-1]] += 1
                        continue
                    to = g.value(row, CARD.toValue)
                    pref = self.onto.value(to, SKOS.prefLabel) if isinstance(to, URIRef) else None
                    key, val = str(g.value(row, CARD.fromValue)), str(pref) if pref is not None else str(to)
                    if key in pairs:  # 같은 원천 값에 짝이 여럿이면 목록으로(예: 업종 코드 하나 → 문서 업종 낱말 여럿)
                        pairs[key] = (pairs[key] if isinstance(pairs[key], list) else [pairs[key]]) + [val]
                    else:
                        pairs[key] = val
                tables[str(table)] = {"file": rel, "pairs": pairs}
        return tables, skipped

    # ---- 문서 종류와 분할 규칙 ----
    def docs(self) -> list[str]:
        return sorted(Path(r).stem for r in self.files if r.startswith("shapes/") and Path(r).stem not in NON_DOC_SHAPES)

    def llm_extraction(self, doc: str) -> bool:
        """문서 종류 개체(card:DocumentKind)의 card:llmExtraction. 적혀 있지 않으면 LLM 추출을 함."""
        g = self.files[f"shapes/{doc}.ttl"]
        for kind in g.subjects(CARD.docId, Literal(doc)):
            value = g.value(kind, CARD.llmExtraction)
            if value is not None:
                return str(value).lower() == "true"
        return True

    def rules(self, doc: str) -> dict:
        if doc not in self._rules:
            path = self.schema_dir / "doc" / doc / "unit_text_rules.json"
            self.sha256[f"schema/doc/{doc}/unit_text_rules.json"] = hashlib.sha256(path.read_bytes()).hexdigest()
            self._rules[doc] = json.loads(path.read_text(encoding="utf-8"))
        return self._rules[doc]

    def _rule_regex(self, g: Graph, ps) -> tuple[str | None, str | None]:
        """규칙으로 채우는 속성의 식과 값 묶음. card:fillRegex 가 없으면 card:fillRuleRef 나 설명이 가리키는 규칙 파일에서 읽음."""
        regex, group = g.value(ps, CARD.fillRegex), g.value(ps, CARD.fillRegexGroup)
        note = str(g.value(ps, CARD.fillNote) or "")
        if regex is None:
            ref = g.value(ps, CARD.fillRuleRef)
            m = re.match(r"doc/([a-z_]+)/unit_text_rules\.json#([a-z_]+)", str(ref)) if ref is not None else \
                re.search(r"doc/([a-z_]+)/unit_text_rules\.json 의 ([a-z_]+)", note)
            if m:
                regex = self.rules(m.group(1)).get(m.group(2))
        if regex is not None and group is None:
            m = re.search(r"\((\w+) 묶음\)", note)
            group = m.group(1) if m else None
        return (str(regex) if regex is not None else None), (str(group) if group is not None else None)

    # ---- Shape ----
    def shapes(self, doc: str) -> list[dict]:
        """문서 종류의 NodeShape 목록(라벨순). 알려진 한계의 클래스, 속성, 관계는 뺌.

        shape: {"label", "cls", "text", "made_by_fill", "only_body", "props": [prop, ...](sh:order 순)}
        prop: {"name", "path", "kind"("value" 또는 "link"), "type"(Neo4j 형), "xsd", "target"(관계의 도착 라벨),
               "fill", "note", "regex", "group", "table", "match_order", "key_order", "prune", "text"}
        """
        if doc in self._shapes:
            return self._shapes[doc]
        g = self.files[f"shapes/{doc}.ttl"]
        out = []
        for shape in g.subjects(RDF.type, SH.NodeShape):
            cls = g.value(shape, SH.targetClass)
            if cls in self.distrusted:
                continue
            props = []
            for ps in g.objects(shape, SH.property):
                path, target = g.value(ps, SH.path), g.value(ps, SH["class"])
                if path in self.distrusted or target in self.distrusted:
                    continue
                order, key_order = g.value(ps, SH.order), g.value(ps, CARD.keyOrder)
                regex, group = self._rule_regex(g, ps)
                datatype = g.value(ps, SH.datatype)
                table = g.value(ps, CARD.fillTable)
                description = g.value(ps, SH.description)
                props.append({
                    "name": self.graph_name(path), "path": path,
                    "kind": "link" if target is not None else "value",
                    "type": XSD_TO_NEO4J.get(datatype, "STRING") if datatype is not None else None,
                    "xsd": datatype, "target": self.graph_name(target) if target is not None else None,
                    "fill": str(g.value(ps, CARD.fill) or LLM_FILL), "note": str(g.value(ps, CARD.fillNote) or ""),
                    "regex": regex, "group": group, "table": str(table) if table is not None else None,
                    "match_order": str(g.value(ps, CARD.matchOrder) or "") or None,
                    "key_order": int(key_order) if key_order is not None else None,
                    "prune": str(g.value(ps, CARD.pruneIfMissing)).lower() == "true",
                    "text": f"{self.label(path)}. {description if description is not None else self.comment(path)}".strip(),
                    "_order": int(order) if order is not None else 999})
            props.sort(key=lambda p: (p["_order"], str(p["path"])))
            out.append({"label": self.graph_name(cls), "cls": cls, "text": f"{self.label(cls)}. {self.comment(cls)}".strip(),
                        "made_by_fill": str(g.value(shape, CARD.nodeMadeBy) or "") == "채우는 단계",
                        "only_body": str(g.value(shape, CARD.onlyBodyUnits)).lower() == "true", "props": props})
        out.sort(key=lambda s: s["label"])
        self._shapes[doc] = out
        return out

    def shape(self, doc: str, label: str) -> dict | None:
        return next((s for s in self.shapes(doc) if s["label"] == label), None)

    def name_rule(self, label: str) -> tuple[str | None, list]:
        """클래스의 대표 이름 속성(card:nameProperty)과 단계 목록(card:nameSteps)."""
        cls = self.class_of(label)
        if cls is None:
            return None, []
        prop, steps = self.onto.value(cls, CARD.nameProperty), self.onto.value(cls, CARD.nameSteps)
        return (self.graph_name(prop) if prop is not None else None), (parse_name_steps(str(steps)) if steps else [])

    # ---- 채우는 단계가 쓰는 작은 도구 ----
    @staticmethod
    def metadata_key(prop: dict) -> str | None:
        """'청크 메타데이터 card_id' 같은 설명에서 메타데이터 칸 이름을, 'item_key' 면 분할 규칙이 읽은 키를 가리킴."""
        if "item_key" in prop["note"]:
            return "item_key"
        m = re.search(r"메타데이터\s+([a-z_]+)", prop["note"])
        return m.group(1) if m else None

    def metadata_value(self, prop: dict, unit: dict):
        key = self.metadata_key(prop)
        if key == "item_key":
            return unit.get("item_key")
        return unit["meta"].get(key) if key else None

    def table_value(self, prop: dict, unit: dict):
        """맞추기 표로 채우는 속성: 설명이 가리키는 메타데이터 칸 값을 표에서 찾아 짝지은 값을 돌려줌."""
        key = self.metadata_key(prop)
        return self.tables[prop["table"]]["pairs"].get(str(unit["meta"].get(key) or "")) if key else None

    @staticmethod
    def regex_all(prop: dict, text: str) -> list[str]:
        """식에 걸린 값(값 묶음)을 나온 순서대로, 같은 값은 한 번만."""
        values = []
        for m in re.finditer(prop["regex"], text, re.M):
            value = m.group(prop["group"]) if prop["group"] else m.group(0)
            if value not in values:
                values.append(value)
        return values

    def regex_first(self, prop: dict, text: str):
        values = self.regex_all(prop, text)
        return values[0] if values else None

    def table_pairs(self, prop: dict) -> dict:
        return self.tables[prop["table"]]["pairs"]

    def find_table_names(self, prop: dict, text: str) -> list[str]:
        """맞추기 표의 이름을 본문에서 찾음. '긴 이름부터'면 긴 이름을 먼저 찾고 찾은 글자 자리는 다시 쓰지 않음."""
        names = sorted(self.table_pairs(prop), key=lambda x: (-len(x), x) if prop["match_order"] == "긴 이름부터" else x)
        used = [False] * len(text)
        found = []
        for name in names:
            start, hit = 0, False
            while (i := text.find(name, start)) >= 0:
                if not any(used[i:i + len(name)]):
                    used[i:i + len(name)] = [True] * len(name)
                    hit = True
                start = i + 1
            if hit:
                found.append(name)
        return found


# ---------------------------------------------------------------------------
# K1 추출 청크 나누기(분할 규칙). 설계 도구 make_units.py 의 split_chunk 와 같은 규칙
# ---------------------------------------------------------------------------
def _trim(text: str, s: int, e: int) -> tuple[int, int]:
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    return s, e


def _item_key(groups: dict, rules: dict) -> str | None:
    """id_format(예: '{card}-{item}', '제{no}조{sub:의{sub}}')으로 항목 키를 만듦."""
    fmt = rules.get("id_format")
    if not fmt:
        return None
    fmt = re.sub(r"\{(\w+):([^{}]*)\{\1\}\}", lambda m: (m.group(2) + "{" + m.group(1) + "}") if groups.get(m.group(1)) else "", fmt)
    return fmt.format(**{k: (v or "") for k, v in groups.items()})


def split_chunk(text: str, rules: dict) -> list[tuple]:
    """청크 본문 하나를 [(시작, 끝, 종류, 본문 여부, 항목 키), ...]로 나눔."""
    if rules["splitter"] == "whole_chunk":
        s, e = _trim(text, 0, len(text))
        m = re.search(rules["id_regex"], text, re.M)
        return [(s, e, rules["unit_kind"], True, m.group("rid") if m else None)]
    marker = re.compile(rules["marker_regex"], re.M)
    next_line = rules.get("marker_next_line_regex")
    marks = [m for m in marker.finditer(text) if not next_line or re.match(next_line, text[m.end():].lstrip("\n"))]
    if not marks:
        for kind in rules["non_marker_chunk_kinds"]:
            if re.search(kind["regex"], text, re.M):
                return [(*_trim(text, 0, len(text)), kind["kind"], kind["body"], None)]
        return [(*_trim(text, 0, len(text)), "other", True, None)]
    out = []
    head_s, head_e = _trim(text, 0, marks[0].start())
    first = marks[0].start()
    if head_e > head_s:
        if re.fullmatch(rules["head_attach_regex"], text[head_s:head_e]):
            first = head_s  # 장 제목이나 카드 이름 한 줄은 첫 항목에 붙임
        else:
            out.append((head_s, head_e, rules["head_other_kind"], True, None))
    for i, m in enumerate(marks):
        s, e = _trim(text, first if i == 0 else m.start(), marks[i + 1].start() if i + 1 < len(marks) else len(text))
        out.append((s, e, rules["unit_kind_for_marker"], True, _item_key(m.groupdict(), rules)))
    return out


def make_units(chunks: list[dict], onto: Ontology) -> list[dict]:
    """청크마다 분할 규칙으로 추출 청크를 만듦. 추출 청크 ID 는 '{chroma_id}#{순번 두 자리}'(설계 시험과 같음)."""
    units = []
    for chunk in chunks:
        doc = chunk["doc_type"]
        if doc not in onto.docs():
            continue
        text = chunk["text"]
        for k, (s, e, kind, body, key) in enumerate(split_chunk(text, onto.rules(doc)), 1):
            units.append({"unit_id": f"{chunk['metadata']['chroma_id']}#{k:02d}", "doc": doc, "chunk_id": chunk["chunk_id"],
                          "kind": kind, "body": bool(body), "item_key": key, "text": text[s:e],
                          "text_hash": sha256_text(text[s:e]), "meta": dict(chunk["metadata"])})
    return units


# ---------------------------------------------------------------------------
# K2 LLM 추출
# ---------------------------------------------------------------------------
class BudgetExceeded(Exception):
    """Groq 호출 상한에 닿음."""


class CallBudget:
    """Groq HTTP 호출 수를 여러 스레드에서 함께 세고 상한을 넘으면 멈춤."""

    def __init__(self, limit: int) -> None:
        self.limit, self.http, self.wait_429, self.retries_429 = limit, 0, 0.0, 0
        self.exceeded = False
        self._lock = threading.Lock()

    def take(self) -> None:
        with self._lock:
            if self.http >= self.limit:
                self.exceeded = True
                raise BudgetExceeded(f"Groq 호출 {self.limit}번 상한에 닿아 멈춤")
            self.http += 1


def chat_once(chat, budget: CallBudget, messages) -> str:
    """ChatGroq 로 한 번 물음. 한도 초과(429)는 서버가 알려 준 시간만큼 기다려 세 번까지 다시 부름(모두 호출 수에 셈)."""
    import groq
    for attempt in range(4):
        budget.take()
        try:
            message = chat.invoke(messages)
        except groq.RateLimitError as error:
            if attempt == 3:
                raise
            wait = 20.0
            headers = getattr(getattr(error, "response", None), "headers", None) or {}
            try:
                wait = float(headers.get("retry-after") or wait)
            except ValueError:
                pass
            if wait > 180:
                raise
            with budget._lock:
                budget.retries_429 += 1
                budget.wait_429 += wait + 1
            time.sleep(wait + 1)
            continue
        content = message.content
        if isinstance(content, list):
            content = "".join(p if isinstance(p, str) else p.get("text", "") for p in content)
        return content
    raise RuntimeError("도달하지 않음")


def clean_llm_json(content: str) -> tuple[str, int]:
    """LLM 응답에서 빈 값(null, 빈 글, 빈 목록)을 가진 속성을 검증 전에 뺌. 못 읽으면 원문 그대로."""
    from neo4j_graphrag.components.entity_relation_extractor import fix_invalid_json
    try:
        data = json.loads(fix_invalid_json(content))
    except Exception:
        return content, 0
    if not isinstance(data, dict):
        return content, 0
    dropped = 0
    for key in ("nodes", "relationships"):
        for item in data.get(key) or []:
            props = item.get("properties") if isinstance(item, dict) else None
            if isinstance(props, dict):
                for name in [k for k, v in props.items() if not present(v)]:
                    del props[name]
                    dropped += 1
    return json.dumps(data, ensure_ascii=False), dropped


def make_extract_llm(chat, budget: CallBudget):
    """neo4j-graphrag 추출기가 부르는 LLMInterface. 응답 원문(last_content)을 남겨 둠."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from neo4j_graphrag.llm import LLMInterface, LLMResponse

    class ExtractLLM(LLMInterface):
        def __init__(self) -> None:
            super().__init__(model_name=chat.model_name)
            self.last_content = ""

        def invoke(self, input, message_history=None, system_instruction=None):
            messages = ([SystemMessage(content=system_instruction)] if system_instruction else []) + [HumanMessage(content=input)]
            self.last_content = chat_once(chat, budget, messages)
            return LLMResponse(content=clean_llm_json(self.last_content)[0])

        async def ainvoke(self, input, message_history=None, system_instruction=None):
            return await asyncio.to_thread(self.invoke, input, message_history, system_instruction)

    return ExtractLLM()


def extract_unit(unit: dict, schema: GraphSchema, chat, budget: CallBudget, retries: int) -> dict:
    """추출 청크 본문 하나를 추출기에 넣음(라이브러리 기본 프롬프트, 예시 없음). 형식 오류면 같은 입력으로 retries번까지 다시 부름.

    반환값: {"content": 응답 원문, "tries": 부른 횟수} 또는 {"error": 오류 한 줄, "tries": 부른 횟수}.
    """
    from neo4j_graphrag.components.entity_relation_extractor import LLMEntityRelationExtractor, OnError
    from neo4j_graphrag.components.types import TextChunk, TextChunks
    llm = make_extract_llm(chat, budget)
    extractor = LLMEntityRelationExtractor(llm=llm, create_lexical_graph=False, on_error=OnError.RAISE)
    last = ""
    for attempt in range(retries + 1):
        try:
            chunks = TextChunks(chunks=[TextChunk(text=unit["text"], index=0, uid=unit["unit_id"])])
            asyncio.run(extractor.run(chunks=chunks, schema=schema, examples=""))
            return {"content": llm.last_content, "tries": attempt + 1}
        except Exception as error:  # 형식 오류나 호출 오류. 상한에 닿았으면 그대로 멈춤
            if budget.exceeded:
                raise BudgetExceeded(str(error)) from error
            last = f"{type(error).__name__}: {str(error)[:160]}"
            print(f"      [추출 시도 {attempt + 1}/{retries + 1} 실패] {unit['unit_id']}: {last[:90]}", flush=True)
    return {"error": last, "tries": retries + 1}


def parse_raw_graph(content: str, prefix: str) -> dict:
    """응답 원문을 그래프 dict 로 바꾸고 노드 ID 앞에 추출 청크 ID 를 붙임(추출 청크끼리 ID 가 겹치지 않게)."""
    from neo4j_graphrag.components.entity_relation_extractor import fix_invalid_json
    cleaned, _ = clean_llm_json(content)
    graph = Neo4jGraph.model_validate(json.loads(fix_invalid_json(cleaned)))
    return {"nodes": [{"id": f"{prefix}:{n.id}", "label": n.label, "properties": dict(n.properties or {})}
                      for n in graph.nodes],
            "relationships": [{"start_node_id": f"{prefix}:{r.start_node_id}", "end_node_id": f"{prefix}:{r.end_node_id}",
                               "type": r.type, "properties": dict(r.properties or {})} for r in graph.relationships]}


def graph_to_dict(graph: Neo4jGraph) -> dict:
    return {"nodes": [{"id": n.id, "label": n.label, "properties": dict(n.properties or {})} for n in graph.nodes],
            "relationships": [{"start_node_id": r.start_node_id, "end_node_id": r.end_node_id, "type": r.type,
                               "properties": dict(r.properties or {})} for r in graph.relationships]}


# ---------------------------------------------------------------------------
# 채우는 단계의 관계 처리(제공)
# ---------------------------------------------------------------------------
def fill_relationships(onto: Ontology, shapes: dict, filled: dict, nodes: list, unit: dict) -> tuple[list, list]:
    """LLM 추출이 아닌 관계를 채움. 반환값: (새로 만든 노드, 관계).

    - 식(card:fillRegex)이 있는 관계: 본문에서 식에 걸린 값마다 도착 클래스의 키만 가진 노드를 만들어 이음(자기 키 값은 뺌).
      키만 가진 노드의 ID 에는 ':ref' 를 넣어, 다른 추출 청크에서 채운 같은 노드와 합쳐지지 않으면 '키만 있는 노드'로 셈
    - 그 밖: 같은 추출 청크에 있는 도착 라벨의 노드마다 이음
    """
    new_nodes, rels = [], []
    for label, shape in shapes.items():
        own_key = next((p for p in shape["props"] if p["kind"] == "value" and p["key_order"] == 0), None)
        for prop in shape["props"]:
            if prop["kind"] != "link" or prop["fill"] == LLM_FILL:
                continue
            for start in filled.get(label, []):
                if prop["regex"]:
                    target_key = next(p for p in shapes[prop["target"]]["props"] if p["key_order"] == 0)
                    own = start["properties"].get(own_key["name"]) if own_key else None
                    targets = []
                    for i, value in enumerate(v for v in onto.regex_all(prop, unit["text"]) if v != own):
                        targets.append({"id": f"{start['id']}:ref:{prop['name']}:{i}", "label": prop["target"],
                                        "properties": {target_key["name"]: value}})
                    new_nodes += targets
                else:
                    targets = [n for n in nodes if n["label"] == prop["target"] and n is not start]
                for target in targets:
                    rels.append({"start_node_id": start["id"], "end_node_id": target["id"], "type": prop["name"],
                                 "properties": {}})
    return new_nodes, rels


def move_llm_relationships(relationships: list, dropped: dict, filled: dict, shapes: dict) -> list:
    """LLM 이 뽑은 관계 정리: 채우는 단계가 만드는 관계 이름은 버리고, 버린 LLM 노드에 걸린 관계는
    같은 추출 청크의 채운 노드(같은 라벨에 하나뿐일 때)로 옮김. 옮길 곳이 없거나 둘 이상이면 버림."""
    fill_rel_names = {p["name"] for s in shapes.values() for p in s["props"] if p["kind"] == "link" and p["fill"] != LLM_FILL}
    out = []
    for rel in relationships:
        if rel["type"] in fill_rel_names:
            continue
        ends = []
        for node_id in (rel["start_node_id"], rel["end_node_id"]):
            if node_id in dropped:
                candidates = filled.get(dropped[node_id], [])
                node_id = candidates[0]["id"] if len(candidates) == 1 else None
            ends.append(node_id)
        if None not in ends:
            out.append({**rel, "start_node_id": ends[0], "end_node_id": ends[1]})
    return out


# ===========================================================================
# 핵심 5단계(강사 답). 교육생 파일 my_onto.py 의 같은 이름 함수와 같은 결과를 내야 함
# ===========================================================================
def build_doc_schema(onto: Ontology, doc: str) -> dict:
    """1단계. 문서 종류의 Shape 에서 neo4j-graphrag GraphSchema(JSON)를 만듦.

    sh:datatype 속성 → 노드 속성, sh:class 속성 → 관계 유형과 패턴, card:pruneIfMissing → EXISTENCE(3단계 함수),
    키(card:keyOrder)가 하나뿐인 값 속성 → UNIQUENESS. 노드 속성은 정해진 것만(additional_properties false).
    """
    node_types, rel_types, patterns, constraints = [], {}, [], []
    for shape in onto.shapes(doc):
        props = []
        for p in shape["props"]:
            prefix = FILL_PREFIX.get(p["fill"], "")
            if p["kind"] == "value":
                props.append({"name": p["name"], "type": p["type"], "description": prefix + p["text"]})
            else:
                rel_types.setdefault(p["name"], {"label": p["name"], "description": prefix + p["text"]})
                patterns.append([shape["label"], p["name"], p["target"]])
        node_types.append({"label": shape["label"], "description": shape["text"], "properties": props,
                           "additional_properties": False})
        constraints += make_prune_constraints(shape)
        keys = [p for p in shape["props"] if p["key_order"] is not None]
        if len(keys) == 1 and keys[0]["kind"] == "value":
            constraints.append({"type": "UNIQUENESS", "node_type": shape["label"], "property_names": [keys[0]["name"]]})
    return {"node_types": node_types, "relationship_types": [rel_types[k] for k in sorted(rel_types)],
            "patterns": sorted(patterns), "constraints": constraints, "additional_node_types": False,
            "additional_relationship_types": False, "additional_patterns": False}


def fill_value(onto: Ontology, prop: dict, unit: dict):
    """2단계 도구. 채우는 방법(card:fill)대로 값 하나를 구함. LLM 추출 속성이면 None(LLM 이 이미 채움)."""
    if prop["fill"] == "메타데이터" and prop["regex"]:
        return onto.regex_first(prop, unit["text"])  # 규칙 식(분할 규칙의 식 포함)으로 본문에서 읽음
    if prop["fill"] == "메타데이터":
        return onto.metadata_value(prop, unit)  # 청크 메타데이터 칸이나 분할 규칙이 읽은 항목 키
    if prop["fill"] == "맞추기 표":
        return onto.table_value(prop, unit)  # 승인된 맞추기 표 줄에서 짝지은 값
    return None


def fill_nodes_of(onto: Ontology, shape: dict, unit: dict) -> list[dict]:
    """2단계 도구. 채우는 단계가 만드는 클래스의 노드 속성 목록. 몇 개를 만들지는 키(keyOrder 0)를 채우는 방법이 정함."""
    values = [p for p in shape["props"] if p["kind"] == "value"]
    key = next(p for p in values if p["key_order"] == 0)
    if key["table"] and key["match_order"]:  # 표의 이름을 본문에서 찾은 만큼. 키는 짝지은 값, 다른 표 속성은 찾은 이름
        names = onto.find_table_names(key, unit["text"])
        return [{p["name"]: (onto.table_pairs(p)[name] if p is key else name) for p in values if p["table"]}
                for name in names]
    if key["regex"]:  # 식에 걸린 값마다 하나
        return [{key["name"]: value} for value in onto.regex_all(key, unit["text"])]
    one = {p["name"]: fill_value(onto, p, unit) for p in values}
    one = {k: v for k, v in one.items() if present(v)}
    return [one] if key["name"] in one else []


def fill_unit(onto: Ontology, doc: str, unit: dict, graph: dict) -> dict:
    """2단계. LLM 추출 직후의 그래프를 채우는 방법대로 채움(가지치기 앞).

    ① 채우는 단계가 노드를 만드는 클래스(card:nodeMadeBy, LLM 추출을 하지 않는 문서는 모든 클래스)의 LLM 노드를 버림
    ② 그 클래스의 노드를 메타데이터, 규칙 식, 맞추기 표로 만듦(card:onlyBodyUnits 면 본문 추출 청크에서만)
    ③ LLM 이 만든 노드의 LLM 추출이 아닌 속성은 지우고 채우는 방법대로 다시 넣음
    ④ 관계: LLM 관계를 옮기거나 버리고, 채우는 관계를 더함(제공 함수)
    """
    shapes = {s["label"]: s for s in onto.shapes(doc)}
    made = {label for label, s in shapes.items() if s["made_by_fill"] or not onto.llm_extraction(doc)}
    dropped = {n["id"]: n["label"] for n in graph["nodes"] if n["label"] in made}
    nodes = [n for n in graph["nodes"] if n["label"] not in made]
    filled = {}
    for label in sorted(made):
        if shapes[label]["only_body"] and not unit["body"]:
            continue
        filled[label] = [{"id": f"{unit['unit_id']}:fill:{label}:{i}", "label": label, "properties": props}
                         for i, props in enumerate(fill_nodes_of(onto, shapes[label], unit))]
        nodes += filled[label]
    for node in nodes:
        if node["label"] in made or node["label"] not in shapes:
            continue
        for p in shapes[node["label"]]["props"]:
            if p["kind"] == "value" and p["fill"] != LLM_FILL:
                node["properties"].pop(p["name"], None)
                value = fill_value(onto, p, unit)
                if present(value):
                    node["properties"][p["name"]] = value
    rels = move_llm_relationships(graph["relationships"], dropped, filled, shapes)
    new_nodes, fill_rels = fill_relationships(onto, shapes, filled, nodes, unit)
    return {"nodes": nodes + new_nodes, "relationships": rels + fill_rels}


def make_prune_constraints(shape: dict) -> list[dict]:
    """3단계 도구. card:pruneIfMissing true 인 값 속성마다 EXISTENCE 제약(가지치기가 값이 빠진 노드를 지움)."""
    return [{"type": "EXISTENCE", "node_type": shape["label"], "property_names": [p["name"]]}
            for p in shape["props"] if p["prune"] and p["kind"] == "value"]


def prune_graph(graph: dict, schema: dict) -> tuple[dict, dict]:
    """3단계. GraphPruning 으로 스키마 밖 노드, 관계, 속성과 EXISTENCE 제약에 걸린 노드를 지움."""
    result = asyncio.run(GraphPruning().run(graph=Neo4jGraph.model_validate(graph), schema=GraphSchema.model_validate(schema)))
    stats = result.pruning_stats
    return graph_to_dict(result.graph), {
        "nodes": Counter(f"{p.label}:{p.pruned_reason.value}" for p in stats.pruned_nodes),
        "properties": Counter(f"{p.label}.{p.item}" for p in stats.pruned_properties),
        "relationships": Counter(f"{p.label}:{p.pruned_reason.value}" for p in stats.pruned_relationships)}


def merge_key(onto: Ontology, node: dict, shape: dict) -> tuple:
    """4단계. 대표 이름 속성에 대표 이름 단계를 적용하고(노드 속성을 바꿈), 키 속성 값으로 합치기 키를 만듦.

    표 찾기 단계(table_exact)는 채우는 단계가 이미 표에서 값을 가져왔으므로 건너뜀. 키가 비면 노드 자신만의 키.
    """
    name_prop, steps = onto.name_rule(node["label"])
    if name_prop and present(node["properties"].get(name_prop)):
        plain = [s for s in steps if not (isinstance(s, list) and s[0] == "table_exact")]
        node["properties"][name_prop] = apply_name_steps(plain, str(node["properties"][name_prop]))
    keys = sorted((p for p in shape["props"] if p["key_order"] is not None), key=lambda p: p["key_order"])
    values = [node["properties"].get(p["name"]) for p in keys]
    if not keys or not all(present(v) for v in values):
        return (node["label"], "anon", node["id"])
    return (node["label"], *[str(v) for v in values])


def check_doc(onto: Ontology, doc: str, merged: dict) -> dict:
    """5단계. 문서 종류의 Shape 와 checks.ttl 만 검사 틀로 골라 pyshacl 로 검사하고 위반을 셈."""
    data, key_only = to_rdf(onto, doc, merged)
    shapes = onto.files[f"shapes/{doc}.ttl"] + onto.files["shapes/checks.ttl"]
    conforms, report, _ = pyshacl.validate(data, shacl_graph=shapes, ont_graph=onto.onto, advanced=False,
                                           inference="none")
    return count_violations(onto, report, shapes, key_only)


# ===========================================================================
# 한 추출 청크 처리, 합치기, 검사 도구(제공)
# ===========================================================================
def drop_empty_props(graph: dict) -> int:
    dropped = 0
    for node in graph["nodes"]:
        for name in [k for k, v in node["properties"].items() if not present(v)]:
            del node["properties"][name]
            dropped += 1
    return dropped


def process_unit(steps, onto: Ontology, doc: str, unit: dict, schema: dict, content: str | None) -> dict:
    """추출 청크 하나: (LLM 응답) → 2단계 채우기 → 3단계 가지치기. steps 는 강사 코드(core_onto) 또는 교육생 코드(my_onto)."""
    info = {"unit_id": unit["unit_id"], "doc": doc, "chunk_id": unit["chunk_id"]}
    if not unit["body"]:
        return {**info, "status": "본문 아님", "nodes": [], "relationships": []}
    if onto.llm_extraction(doc):
        if content is None:
            return {**info, "status": "추출 실패", "nodes": [], "relationships": []}
        graph = parse_raw_graph(content, unit["unit_id"])
    else:
        graph = {"nodes": [], "relationships": []}
    info["raw"] = {"nodes": len(graph["nodes"]), "relationships": len(graph["relationships"])}
    filled = steps.fill_unit(onto, doc, unit, graph)
    drop_empty_props(filled)
    info["filled"] = {"nodes": len(filled["nodes"]), "relationships": len(filled["relationships"])}
    # 라이브러리 검증이 넘겨준 dict 를 바꾸므로 사본을 넘김
    pruned, stats = steps.prune_graph(filled, json.loads(json.dumps(schema))) if filled["nodes"] else (filled, {})
    return {**info, "status": "ok", "nodes": pruned["nodes"], "relationships": pruned["relationships"],
            "pruned": {k: dict(v) for k, v in stats.items()}}


def key_text(key: tuple) -> str:
    return json.dumps(list(key), ensure_ascii=False)


def merge_doc(steps, onto: Ontology, doc: str, results: list[dict]) -> dict:
    """문서 종류 하나의 추출 청크 결과를 4단계 merge_key 로 합침. 속성이 다르면 먼저 나온 값을 남기고 충돌 수를 셈."""
    shapes = {s["label"]: s for s in onto.shapes(doc)}
    nodes, keyof, conflicts = {}, {}, 0
    for result in results:
        for node in result["nodes"]:
            if node["label"] not in shapes:
                continue
            key = steps.merge_key(onto, node, shapes[node["label"]])
            keyof[node["id"]] = key
            merged = nodes.setdefault(key, {"key": key_text(key), "label": node["label"], "props": {}, "units": [],
                                            "chunk_ids": [], "ref_only": True, "seen": 0})
            merged["seen"] += 1
            merged["ref_only"] = merged["ref_only"] and ":ref:" in node["id"]
            for name, value in node["properties"].items():
                if name in merged["props"] and merged["props"][name] != value:
                    conflicts += 1
                merged["props"].setdefault(name, value)
            if result["unit_id"] not in merged["units"]:
                merged["units"].append(result["unit_id"])
            if result["chunk_id"] not in merged["chunk_ids"]:
                merged["chunk_ids"].append(result["chunk_id"])
    rels = {}
    for result in results:
        for rel in result["relationships"]:
            a, b = keyof.get(rel["start_node_id"]), keyof.get(rel["end_node_id"])
            if a is not None and b is not None:
                rels.setdefault((a, rel["type"], b), {"from": key_text(a), "type": rel["type"], "to": key_text(b)})
    return {"nodes": list(nodes.values()), "relationships": list(rels.values()), "conflicts": conflicts}


def merge_all(merged_by_doc: dict) -> dict:
    """문서 종류별로 합친 결과를 한 그래프로 모음(예: 상담이 말한 카드상품과 혜택 안내서의 카드상품이 같은 키면 한 노드)."""
    nodes, rels = {}, {}
    for doc, merged in merged_by_doc.items():
        for node in merged["nodes"]:
            m = nodes.setdefault(node["key"], {"key": node["key"], "label": node["label"], "props": {}, "units": [],
                                               "chunk_ids": [], "doc_types": [], "ref_only": True})
            for name, value in node["props"].items():
                m["props"].setdefault(name, value)
            m["units"] += [u for u in node["units"] if u not in m["units"]]
            m["chunk_ids"] += [c for c in node["chunk_ids"] if c not in m["chunk_ids"]]
            m["ref_only"] = m["ref_only"] and node["ref_only"]
            if doc not in m["doc_types"]:
                m["doc_types"].append(doc)
        for rel in merged["relationships"]:
            rels.setdefault((rel["from"], rel["type"], rel["to"]), rel)
    return {"nodes": list(nodes.values()), "relationships": list(rels.values())}


def to_rdf(onto: Ontology, doc: str, merged: dict) -> tuple[Graph, set]:
    """합친 결과를 RDF 로 바꿈. 노드는 키 해시 IRI, 값은 Shape 의 자료형을 붙인 리터럴. 반환값: (데이터 그래프, 키만 있는 노드 IRI)."""
    dtype = {p["name"]: p["xsd"] for s in onto.shapes(doc) for p in s["props"] if p["kind"] == "value"}
    path = {p["name"]: p["path"] for s in onto.shapes(doc) for p in s["props"]}
    cls = {s["label"]: s["cls"] for s in onto.shapes(doc)}
    data, iri, key_only = Graph(), {}, set()
    for node in merged["nodes"]:
        iri[node["key"]] = URIRef(str(CARD) + "n_" + sha256_text(node["key"])[:16])
    for node in merged["nodes"]:
        subject = iri[node["key"]]
        data.add((subject, RDF.type, cls[node["label"]]))
        if node["ref_only"]:
            key_only.add(subject)
        for name, value in node["props"].items():
            if name in path:
                data.add((subject, path[name], typed_literal(value, dtype.get(name))))
    for rel in merged["relationships"]:
        if rel["type"] in path and rel["from"] in iri and rel["to"] in iri:
            data.add((iri[rel["from"]], path[rel["type"]], iri[rel["to"]]))
    return data, key_only


def typed_literal(value, datatype) -> Literal:
    """Shape 의 자료형에 맞춘 리터럴. 맞출 수 없으면 글자 그대로(검사가 자료형 위반으로 잡음)."""
    try:
        if datatype == XSD.integer and not isinstance(value, bool) and re.fullmatch(r"-?\d+(\.0+)?", str(value).strip()):
            return Literal(int(float(str(value).strip())), datatype=XSD.integer)
        if datatype == XSD.decimal and not isinstance(value, bool) and re.fullmatch(r"-?\d+(\.\d+)?", str(value).strip()):
            return Literal(Decimal(str(value).strip()), datatype=XSD.decimal)
        if datatype == XSD.boolean and isinstance(value, bool):
            return Literal(value, datatype=XSD.boolean)
        if datatype in (XSD.date, XSD.gYearMonth) and isinstance(value, str):
            return Literal(value.strip(), datatype=datatype)
    except (InvalidOperation, ValueError):
        pass
    return Literal(str(value))


def count_violations(onto: Ontology, report: Graph, shapes: Graph, key_only: set) -> dict:
    """검사 결과 그래프에서 위반을 규칙(Shape | 검사 종류 | 속성)별로 셈. 키만 있는 노드에 걸린 위반은 따로 셈."""
    def short(u) -> str:
        s = str(u)
        for prefix, base in (("card", str(CARD)), ("sh", str(SH))):
            if s.startswith(base):
                return f"{prefix}:{s[len(base):]}"
        return s
    rules, excluded, samples = Counter(), Counter(), {}
    for result in report.subjects(RDF.type, SH.ValidationResult):
        shape = report.value(result, SH.sourceShape)
        if isinstance(shape, BNode):
            parents = list(shapes.subjects(SH.property, shape))
            shape = parents[0] if parents else shape
        path = report.value(result, SH.resultPath)
        rule = (f"{short(shape)} | {short(report.value(result, SH.sourceConstraintComponent)).replace('sh:', '')} | "
                f"{short(path) if path is not None and not isinstance(path, BNode) else '-'}")
        if report.value(result, SH.focusNode) in key_only:
            excluded[rule] += 1
            continue
        rules[rule] += 1
        samples.setdefault(rule, str(report.value(result, SH.resultMessage))[:120])
    return {"violations": sum(rules.values()), "by_rule": dict(rules), "messages": samples,
            "key_only_nodes": len(key_only), "key_only_violations": sum(excluded.values()),
            "key_only_by_rule": dict(excluded)}
