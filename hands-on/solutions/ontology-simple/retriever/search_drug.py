"""안전상비의약품 검색기. 질문을 역량 질문 하나에 맞추고, 그 질문의 지식 경로대로 근거를 모아 답함.

실행(ontology-simple 폴더에서):
  ../ontology/.venv/Scripts/python.exe retriever/search_drug.py --qid E03   평가 문항 하나(E01 ~ E15, data/eval_questions.json)를 돌림
  ../ontology/.venv/Scripts/python.exe retriever/search_drug.py --eval      평가 문항 전체를 돌려 data/eval_result.md 를 씀

단계 4개: R1 질문 읽기 -> R2 키 찾기 -> R3 근거 모으기 -> R4 답 만들기. 순서는 answer_question 이 정함.
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import groq
import neo4j
import psycopg
from dotenv import dotenv_values
from langchain_cohere import CohereEmbeddings
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq

HERE = Path(__file__).resolve().parent
BASE = HERE.parent                 # ontology-simple/
REPO = HERE.parents[3]             # hybrid-ai/
sys.path.insert(0, str(BASE / "indexer"))
import onto as ot  # noqa: E402  (인덱서의 Turtle 읽기 도구를 가져다 씀)

DATA = HERE / "data"
RDB = "host=localhost port=5433 dbname=safedrug user=drug_reader password=safedrug"  # 교육용 읽기 전용 계정
NEO4J_URI = "bolt://localhost:7687"
LLM_MODEL, LLM_MAX_TOKENS, LLM_TIMEOUT = "openai/gpt-oss-120b", 16000, 180
GROQ_CALL_LIMIT = 50               # 한 번 실행(평가 전체 포함)의 Groq 호출 상한
EMBED_MODEL = "embed-v5.0-fast"
DISCLAIMER = "※ 의료 상담이 아님. 복용 전 약사와 상의하세요."


def secret(name: str, path: Path = REPO / "secrets" / ".env") -> str:
    value = (dotenv_values(path).get(name) or "").strip()
    if not value:
        raise SystemExit(f"{path} 에 {name}=... 줄이 필요함")
    return value


class Tools:
    """검색기가 쓰는 연결 모음: RDB(읽기 전용), Neo4j(읽기), Groq, Cohere, 온톨로지. 조회 때마다 trace 에 요약을 남김."""

    def __init__(self) -> None:
        self.onto = ot.load_ontology(BASE / "ttl")
        self.db = psycopg.connect(RDB, autocommit=True)
        pw = secret("NEO4J_PASSWORD", REPO / "backing-services" / "neo4j" / ".env")
        self.neo = neo4j.GraphDatabase.driver(NEO4J_URI, auth=("neo4j", pw), connection_timeout=30)
        self.chat = ChatGroq(model=LLM_MODEL, api_key=secret("GROQ_API_KEY"), temperature=0, max_tokens=LLM_MAX_TOKENS,
                             timeout=LLM_TIMEOUT, max_retries=0)
        self.embedder = CohereEmbeddings(model=EMBED_MODEL, cohere_api_key=secret("COHERE_API_KEY"), max_retries=3)
        self.calls, self.trace = 0, []
        self.groups = ot.code_list(self.onto, ot.read_classes(self.onto)["EfficacyGroup"]["code_list"])
        self.cp = {n: ot.crossing(self.onto, n) for n in ("CP-02", "CP-05", "CP-06")}  # 연결 지점: 쓸 표와 규칙을 명세에서 읽음
        cp2 = self.cp["CP-02"]  # CP-02 가 가리키는 성분 매핑표. 연결 상태가 승인이 아니면 표를 쓰지 않고 이름 그대로 찾음
        self.ing_rows = ot.approved_rows(self.onto, cp2["matchTable"]) if cp2["linkStatus"] == "승인" else []
        self.person_rows = ot.label_rows(self.onto, ot.DRUG.PersonScheme)  # 동의어: 사람 개념의 이름들
        self.group_rows = ot.label_rows(self.onto, ot.DRUG.EfficacyGroupScheme)  # 동의어: 효능군의 다른 이름
        self.expand = True  # False 면 동의어와 상위 개념으로 넓히지 않음(--no-expand, 온톨로지 적용 전과 견줄 때)

    def ask(self, system: str, user: str) -> str:
        """Groq 에 한 번 물음(호출 수에 셈). 한도 초과(429)는 20초 기다려 다시 부름."""
        for attempt in range(3):
            if self.calls >= GROQ_CALL_LIMIT:
                raise SystemExit(f"Groq 호출 {GROQ_CALL_LIMIT}번 상한에 닿아 멈춤")
            self.calls += 1
            try:
                return self.chat.invoke([SystemMessage(content=system), HumanMessage(content=user)]).content
            except groq.RateLimitError:
                if attempt == 2:
                    raise
                time.sleep(20)

    def sql(self, label: str, query: str, args: tuple = ()) -> list[tuple]:
        rows = self.db.execute(query, args).fetchall()
        self.trace.append({"조회": label, "종류": "RDB", "행 수": len(rows)})
        return rows

    def cypher(self, label: str, query: str, **params) -> list[dict]:
        rows = [dict(r) for r in self.neo.execute_query(query, params)[0]]
        self.trace.append({"조회": label, "종류": "그래프", "행 수": len(rows)})
        return rows

    def chunks(self, ids: list[str]) -> list[dict]:
        """청크 ID 목록의 본문을 읽음."""
        return self.cypher("청크 본문", "MATCH (c:DrugChunk) WHERE c.chunk_id IN $ids RETURN c.chunk_id AS id, c.text AS text ORDER BY id", ids=ids)

    def variants(self, name: str) -> list[str]:
        """성분 매핑표(분류, CP-02)에서 같은 성분의 approved 표기 변형을 모두 모음. 표에 없으면 이름 그대로."""
        reps = {to for f, to in self.ing_rows if name in (f, to)}
        return sorted({f for f, to in self.ing_rows if to in reps} | {name})

    def synonyms(self, word: str, rows: list[tuple[str, str]]) -> list[str]:
        """동의어(skos:altLabel): 낱말 속 개념 이름을 같은 개념의 모든 이름으로 바꾼 낱말 목록. 예) 임산부 -> 임산부, 임부, 임신부."""
        found = ot.find_words(word, rows) if self.expand else []
        out = {word}
        for name, pref in found:
            out |= {word.replace(name, other) for other, p in rows if p == pref}
        return sorted(out)

    def classes_to_ingredients(self, cls: str) -> list[str]:
        """상위 개념(skos:broader): 약효 분류와 그 하위 개념을 모두 펼친 이름. 예) 소염진통제 -> 비스테로이드성 소염진통제, 이부프로펜."""
        cp = self.cp["CP-06"]  # CP-06: 약효 분류 코드 목록과 상위 개념으로 건넘
        if not self.expand or cp["linkStatus"] != "승인":
            return []
        names = {n for n, _ in ot.label_rows(self.onto, cp["matchTable"])}  # CP-06 이 가리키는 코드 목록의 이름만
        return [n for n in ot.narrower_labels(self.onto, cls) if n in names]

    def items_by_names(self, cp_id: str, label: str, names: list[str]) -> list[str]:
        """연결 지점의 도착 자리(toPlace, 'RDB 표.칸')에서 이름 가운데 하나를 가진 품목(item_seq)을 읽음."""
        table, col = ot.place(self.onto, self.cp[cp_id]["toPlace"]).split(".")
        q = psycopg.sql.SQL("SELECT DISTINCT item_seq FROM {} WHERE {} = ANY(%s) ORDER BY item_seq").format(psycopg.sql.Identifier(table), psycopg.sql.Identifier(col))
        return [r[0] for r in self.sql(label, q, (names,))]

    def group_items(self, group: str) -> list[str]:
        """효능군 노드에 IN_GROUP 으로 이어진 품목(CP-03)."""
        rows = self.cypher(f"효능군 {group} 의 품목", "MATCH (p:Product)-[:IN_GROUP]->(:EfficacyGroup {group_name: $g}) RETURN p.item_seq AS s ORDER BY s", g=group)
        return [r["s"] for r in rows]


# ===========================================================================
# R1. 질문 읽기
# ===========================================================================
def read_cq_table() -> dict:
    """역량 질문 문서의 2절 표에서 번호, 질문, 지식 경로를 읽음(코드에 박지 않음)."""
    text = (BASE / "schema/competency_questions.md").read_text(encoding="utf-8")
    section = text.split("## 2.")[1].split("### 경로를")[0]
    return {m[0]: {"question": m[1], "route": m[2]} for m in re.findall(r"^\| (CQ-\d+) \| (.+?) \| (.+?) \|", section, re.M)}


def read_question(question: str, cqs: dict, tools: Tools) -> dict:
    """R1. 질문 읽기: Groq 로 질문을 역량 질문 하나와 찾을 낱말(JSON)로 바꿈.

    교재 개념: 역량 질문 -> 지식 경로. 맞는 역량 질문이 없으면 cq 는 "없음".
    """
    listing = "\n".join(f"- {k}: {v['question']} (경로: {v['route']})" for k, v in cqs.items())
    system = "너는 안전상비의약품 질문을 분류하는 도구다. 설명 없이 JSON 객체 하나만 답한다."
    user = f"""역량 질문 목록:
{listing}

사용자 질문을 위 역량 질문 가운데 같은 종류 하나에 맞추고, 아래 키를 가진 JSON 으로 답해라.
- cq: 맞는 역량 질문 번호(CQ-01 형식). 목록에 맞는 것이 없으면 "없음"
- product_name: 질문에 나온 제품명(예: 판콜에이내복액, 타이레놀). 없으면 ""
- ingredient_name: 질문에 나온 성분명. 없으면 ""
- group_name: 질문에 나온 약 종류 낱말을 그대로(예: 소화제, 해열제). 없으면 ""
- person_text: 먹으면 안 되는 사람. 나이는 「N세 이하」 꼴로 쓰고, 사람을 가리키는 낱말은 질문에 나온 그대로(예: 7세 이하, 임산부, 소아). 없으면 ""

질문: {question}"""
    content = tools.ask(system, user)
    data = json.loads(re.search(r"\{.*\}", content, re.S).group(0))
    return {k: str(data.get(k) or "").strip() for k in ("cq", "product_name", "ingredient_name", "group_name", "person_text")}


# ===========================================================================
# R2. 키 찾기
# ===========================================================================
def find_item(name: str, tools: Tools) -> list[tuple[str, str]]:
    """R2. 키 찾기: 제품명으로 RDB 허가정보에서 품목기준코드(item_seq)를 찾음(빈칸 무시 부분 일치).

    교재 개념: 동일 규칙(CP-01). 문서와 RDB 는 품목기준코드 값이 같으면 같은 품목임.
    """
    if not name:
        return []
    return tools.sql(f"제품명 '{name}' -> item_seq", "SELECT item_seq, product_name FROM permit_info "
                     "WHERE replace(product_name, ' ', '') ILIKE '%%' || replace(%s, ' ', '') || '%%' ORDER BY item_seq", (name,))


# ===========================================================================
# R3. 근거 모으기 (역량 질문마다 조회 차례가 다름. competency_questions.md 3절과 같음)
# ===========================================================================
def by_ingredient(p: dict, item: str | None, t: Tools) -> dict:
    """CQ-01. 성분 표기 변형을 모아 RDB ingredient 에서 품목을 읽음(DB 조회)."""
    names = t.variants(p["ingredient_name"])
    items = t.items_by_names("CP-02", f"성분 표기 {names} 를 가진 품목", names)  # CP-02 의 도착 자리(RDB 성분 칸)
    return {"items": items, "facts": [f"성분 표기 변형(성분 매핑표): {', '.join(names)}"]}


def avoid_with(p: dict, item: str | None, t: Tools) -> dict:
    """CQ-02. 품목의 금지 낱말을 읽고, 성분(CP-02)과 효능군(CP-04, CP-03)으로 다른 품목을 찾음(DB와 문서의 조합)."""
    if not item:
        return {"items": [], "facts": ["품목을 찾지 못함"]}
    ing, cls = (ot.place(t.onto, t.cp[n]["fromPlace"]) for n in ("CP-02", "CP-06"))  # 연결 지점의 출발 자리(그래프 속성 이름)
    words = t.cypher("품목의 AVOID_WITH 낱말", "MATCH (:Product {item_seq: $s})-[:AVOID_WITH]->(a) OPTIONAL MATCH (a)-[:REFERS_TO_GROUP]->(g) "
                     f"RETURN a.target_name AS word, a.`{ing}` AS ing, a.`{cls}` AS cls, g.group_name AS grp, "
                     "[(a)-[:FROM_CHUNK]->(c) WHERE c.item_seq = $s | c.chunk_id] AS chunks", s=item)
    reasons: dict[str, list] = {}
    for w in words:
        if w["ing"]:  # CP-02: 대표 성분명을 표기 변형으로 넓혀 도착 자리(RDB 성분 칸)에서 찾음
            for s in t.items_by_names("CP-02", f"성분 {w['ing']} 의 품목", t.variants(w["ing"])):
                reasons.setdefault(s, []).append(f"금지 낱말 '{w['word']}' (성분 {w['ing']})")
        if w["cls"]:  # CP-06 상위 개념: 약효 분류를 하위 개념까지 펼쳐 성분을 모음
            names = sorted({v for n in t.classes_to_ingredients(w["cls"]) for v in t.variants(n)})
            for s in t.items_by_names("CP-06", f"약효 분류 {w['cls']} 의 하위 성분 {names} 의 품목", names):
                reasons.setdefault(s, []).append(f"금지 낱말 '{w['word']}' (약효 분류 {w['cls']})")
        if w["grp"]:
            for s in t.group_items(w["grp"]):
                reasons.setdefault(s, []).append(f"금지 낱말 '{w['word']}' (효능군 {w['grp']})")
    reasons.pop(item, None)  # 자기 자신은 뺌
    chunk_ids = sorted({c for w in words for c in w["chunks"]})
    return {"items": sorted(reasons), "reasons": reasons, "chunks": t.chunks(chunk_ids),
            "facts": ["이 품목의 금지 낱말 전체(품목이 아닌 것 포함): " + "; ".join(w["word"] for w in words)]}


def not_for(p: dict, item: str | None, t: Tools) -> dict:
    """CQ-03. 쓰면 안 되는 사람 낱말(NoUseGroup)에 NOT_FOR 로 이어진 품목과 그 낱말이 나온 S4 청크를 읽음(문서 검색)."""
    words = [w.split() for w in t.synonyms(p["person_text"], t.person_rows)]  # 동의어로 넓힌 낱말들(낱말마다 띄어쓰기 단위로 나눔)
    rows = t.cypher(f"NoUseGroup 낱말에 {words} 중 하나의 모든 조각이 포함된 품목", "MATCH (x:Product)-[:NOT_FOR]->(n:NoUseGroup) "
                    "WHERE any(ws IN $ws WHERE all(w IN ws WHERE n.no_use_name CONTAINS w)) AND ($g = '' OR (x)-[:IN_GROUP]->(:EfficacyGroup {group_name: $g})) "
                    "RETURN x.item_seq AS s, n.no_use_name AS word, [(n)-[:FROM_CHUNK]->(c) WHERE c.item_seq = x.item_seq | c.chunk_id] AS chunks "
                    "ORDER BY s", ws=words, g=p["group_name"])
    reasons: dict[str, list] = {}
    for r in rows:
        reasons.setdefault(r["s"], []).append(f"낱말 '{r['word']}'")
    return {"items": sorted(reasons), "reasons": reasons, "chunks": t.chunks(sorted({c for r in rows for c in r["chunks"]}))}


def expired(p: dict, item: str | None, t: Tools) -> dict:
    """CQ-04. 안전상비약 목록과 허가정보를 item_seq 로 이어 허가 상태가 정상이 아닌 품목을 읽음(DB 조회)."""
    rows = t.sql("목록 품목 중 허가 상태가 정상이 아닌 것", "SELECT s.item_seq FROM safe_drug_list s JOIN permit_info p USING (item_seq) "
                 "WHERE coalesce(p.cancel_type, '정상') <> '정상' ORDER BY 1")
    return {"items": [r[0] for r in rows]}


def storage(p: dict, item: str | None, t: Tools) -> dict:
    """CQ-05. RDB 의 저장방법과 같은 item_seq 의 보관 절(S7) 청크를 함께 읽음(DB와 문서의 조합, CP-01)."""
    if not item:
        return {"items": [], "facts": ["품목을 찾지 못함"]}
    rows = t.sql("저장방법", "SELECT storage FROM safe_drug_list WHERE item_seq = %s", (item,))
    return {"items": [item], "chunks": t.chunks([f"{item}-S7"]), "facts": [f"저장방법(RDB): {rows[0][0]}" if rows else "목록에 없음"]}


def common_ingredient(p: dict, item: str | None, t: Tools) -> dict:
    """CQ-06. 효능군의 품목을 그래프에서 읽고(CP-03), 그 품목 모두에 포함된 대표 성분명을 RDB 에서 구함(DB와 문서의 조합)."""
    items = t.group_items(p["group_name"]) if p["group_name"] else []
    rows = t.sql("효능군 품목의 성분", "SELECT item_seq, ingredient_name FROM ingredient WHERE item_seq = ANY(%s)", (items,)) if items else []
    rep = dict(t.ing_rows)  # 표기 변형 -> 대표 성분명
    owners: dict[str, set] = {}
    for s, name in rows:
        owners.setdefault(rep.get(name, name), set()).add(s)
    common = sorted(n for n, s in owners.items() if len(s) == len(items))
    return {"items": items, "values": common, "facts": [f"모든 품목({len(items)}개)에 포함된 성분: {', '.join(common) or '없음'}"]}


ROUTES = {"CQ-01": by_ingredient, "CQ-02": avoid_with, "CQ-03": not_for, "CQ-04": expired, "CQ-05": storage, "CQ-06": common_ingredient}


def gather_evidence(question: str, p: dict, item: str | None, t: Tools) -> dict:
    """R3. 근거 모으기: 역량 질문의 경로대로 RDB 와 그래프를 조회함. 맞는 역량 질문이 없으면 문서 벡터 검색 상위 5개만.

    교재 개념: 지식 경로(DB 조회, 문서 검색, DB와 문서의 조합), 연결 지점 CP-01 ~ CP-04.
    """
    if p["cq"] in ROUTES:
        return ROUTES[p["cq"]](p, item, t)
    vector = t.embedder.embed_query(question)
    rows = t.cypher("문서 벡터 검색 상위 5개", "CYPHER 25 MATCH (node:DrugChunk) SEARCH node IN (VECTOR INDEX drug_chunk_embedding FOR $v LIMIT 5) "
                    "SCORE AS score RETURN node.chunk_id AS id, node.text AS text ORDER BY score DESC", v=vector)
    return {"items": [], "chunks": rows, "facts": ["역량 질문에 맞지 않아 문서 벡터 검색 결과만 근거로 씀"]}


# ===========================================================================
# R4. 답 만들기
# ===========================================================================
def make_answer(question: str, p: dict, ev: dict, found: list, t: Tools) -> str:
    """R4. 답 만들기: 품목 코드를 제품명과 허가 상태로 바꾸고 근거만 써서 답함. 허가가 끝난 품목은 그 사실을 밝힘.

    교재 개념: 근거 기반 답(출처 청크 ID 표기), 연결 지점 CP-05(목록 품목과 현행 품목이 끊김).
    """
    info = {r[0]: (r[1], r[2] or "정상") for r in t.sql("답 품목의 제품명과 허가 상태", "SELECT item_seq, product_name, cancel_type FROM permit_info "
            "WHERE item_seq = ANY(%s) ORDER BY item_seq", (ev["items"],))} if ev["items"] else {}
    lines = [f"- {s} {info[s][0]} (허가 상태: {info[s][1]})" + (" 이유: " + "; ".join(ev["reasons"][s]) if s in ev.get("reasons", {}) else "")
             for s in ev["items"] if s in info]
    parts = ["답 후보 품목:\n" + "\n".join(lines)] if lines else []
    parts += ev.get("facts", []) + [f"[{c['id']}] {c['text'][:900]}" for c in ev.get("chunks", [])]
    if len(found) > 1:
        parts.append("제품명이 여러 품목에 맞아 첫째 품목 기준으로 답함. 맞은 품목: " + ", ".join(f"{s} {n}" for s, n in found))
    system = "너는 안전상비의약품 안내 도우미다. 아래 근거에 적힌 내용만 쓴다. 근거에 답이 없으면 '근거에서 확인되지 않음'이라고 답한다. 계산이나 의학 판단을 하지 않는다."
    if p["cq"] not in ROUTES:  # 범위 밖 질문은 용량 같은 값을 옮기거나 계산하지 않고 범위 밖이라고 답함(모른다고 답하는 기준)
        system += (" 이 질문은 이 안내의 범위 밖이다. '이 안내의 범위 밖 질문입니다.'로 시작해 근거에서 값이나 용량을 옮기지 말고, "
                   "약사나 의사에게 물으라고 안내한 뒤, 관련 있어 보이는 근거 청크 ID만 참고로 적어라.")
    user = ("근거:\n" + "\n".join(parts) + f"\n\n질문: {question}\n\n한국어 존댓말로 간결하게 답해라. 답 후보 품목이 있으면 모두 제품명으로 먼저 나열하고 이유를 덧붙여라. 품목이 아닌 금지 낱말은 마지막에 따로 적어라. 문서에서 가져온 내용에는 [청크ID]를 붙여라.")
    answer = t.ask(system, user).strip()
    expired_items = [f"{s} {info[s][0]}({info[s][1]})" for s in info if info[s][1] != "정상"]
    cp = t.cp["CP-05"]  # CP-05: 목록 품목과 현행 품목. 연결 상태가 끊김이면 그 사유를 답에 밝힘
    if expired_items and cp["linkStatus"] == "끊김":
        answer += ("\n※ 허가 취하(폐업) 품목 기준 정보: " + ", ".join(expired_items) + ". 현행 제품의 정보가 아닐 수 있음"
                   f"(연결 지점 CP-05 「{cp['label']}」 끊김: {cp['lookupOrder']})")
    return answer + "\n" + DISCLAIMER


# ===========================================================================
# 한 질문 처리, 평가, main
# ===========================================================================
def answer_question(question: str, t: Tools, cqs: dict) -> dict:
    """질문 하나를 R1 ~ R4 로 처리하고 기록(dict)을 돌려줌. data/logs/ 에도 JSON 으로 남김."""
    start, calls0, t.trace = time.time(), t.calls, []
    p = read_question(question, cqs, t)
    if p["group_name"] and t.expand:  # 동의어: 효능군의 다른 이름을 대표 이름으로(예: 해열제 -> 해열진통제)
        p["group_name"] = next((pref for name, pref in t.group_rows if name == p["group_name"]), p["group_name"])
    found = find_item(p["product_name"], t) if p["cq"] in ("CQ-02", "CQ-05") else []
    ev = gather_evidence(question, p, found[0][0] if found else None, t)
    answer = make_answer(question, p, ev, found, t)
    record = {"질문": question, "cq": p["cq"], "경로": cqs[p["cq"]]["route"] if p["cq"] in cqs else "문서 벡터 검색", "읽은 값": p,
              "찾은 품목": found, "조회": t.trace, "답 품목": ev["items"], "답 값": ev.get("values", []),
              "근거 청크": [c["id"] for c in ev.get("chunks", [])], "facts": ev.get("facts", []), "답": answer,
              "걸린 시간(초)": round(time.time() - start, 1), "LLM 호출": t.calls - calls0}
    (DATA / "logs").mkdir(parents=True, exist_ok=True)
    (DATA / "logs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{abs(hash(question)) % 10000:04d}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return record


def judge(item: dict, rec: dict) -> tuple[str, str, bool]:
    """평가 문항 하나의 기대와 결과를 글로 만들고 정답 여부를 가림."""
    kind, exp = item["kind"], item["expected"]
    if rec["cq"] != item["cq"]:
        return str(exp), f"cq={rec['cq']}", False
    if kind == "items":
        return ", ".join(exp), ", ".join(rec["답 품목"]), set(exp) == set(rec["답 품목"])
    if kind == "values":
        return ", ".join(exp), ", ".join(rec["답 값"]), set(exp) == set(rec["답 값"])
    if kind == "chunk":
        got = f"{', '.join(rec['근거 청크'])} / {'; '.join(rec['facts'])}"
        return f"{exp['chunk_id']}, 저장방법 '{exp['storage']}'", got, exp["chunk_id"] in rec["근거 청크"] and exp["storage"] in got
    return "cq 없음, 답이 '범위 밖'으로 시작", f"cq={rec['cq']}, {rec['답'][:24]}", "범위 밖" in rec["답"][:30]  # kind == "none"


def run_eval(t: Tools, cqs: dict) -> None:
    """평가 문항 전체를 돌려 data/eval_result.md 에 표로 씀."""
    items = json.loads((DATA / "eval_questions.json").read_text(encoding="utf-8"))
    rows, wrong = [], []
    for it in items:
        try:
            rec = answer_question(it["question"], t, cqs)
            exp, got, ok = judge(it, rec)
        except Exception as error:  # 한 문항이 실패해도 나머지를 계속 돌림
            rec, exp, got, ok = {"걸린 시간(초)": 0, "LLM 호출": 0}, str(it["expected"]), f"오류 {type(error).__name__}: {str(error)[:80]}", False
        print(f"{it['id']} {'맞음' if ok else '틀림'} {rec['걸린 시간(초)']}초 {it['question']}", flush=True)
        rows.append(f"| {it['id']} | {it['question']} | {exp} | {got} | {'맞음' if ok else '틀림'} | {rec['걸린 시간(초)']} | {rec['LLM 호출']} |")
        if not ok:
            wrong.append(f"- {it['id']}: {it['question']} -> {got}")
    done = sum(r.count("| 맞음 |") for r in rows)
    name = "eval_result.md" if t.expand else "eval_result_no_expand.md"  # 넓히지 않은 실행은 따로 남겨 견줌
    md = [f"# 검색기 평가 결과 ({time.strftime('%Y-%m-%d')}{'' if t.expand else ', 동의어와 상위 개념 넓히기 끔'})", "", f"정답 {done} / {len(rows)}문항, Groq 호출 {t.calls}번  ",
          "", "| 문항 | 질문 | 기대 | 결과 | 정답 | 시간(초) | LLM 호출 |", "|------|------|------|------|------|----------|----------|"] + rows
    md += ["", "## 틀린 문항", ""] + (wrong or ["없음"])
    (DATA / name).write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"정답 {done}/{len(rows)}, Groq 호출 {t.calls}번 -> retriever/data/{name}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    items = {it["id"]: it for it in json.loads((DATA / "eval_questions.json").read_text(encoding="utf-8"))}
    ap = argparse.ArgumentParser(description="안전상비의약품 검색기. 질문은 평가 문항 번호로 고름")
    ap.add_argument("--qid", type=str.upper, choices=sorted(items), metavar="QID", help=f"평가 문항 번호({min(items)} ~ {max(items)})")
    ap.add_argument("--eval", action="store_true", help="평가 문항 전체를 돌림")
    ap.add_argument("--no-expand", action="store_true", help="동의어와 상위 개념으로 넓히지 않음(온톨로지 적용 전과 견줄 때)")
    args = ap.parse_args()
    if not args.qid and not args.eval:
        ap.error(f"--qid({min(items)} ~ {max(items)})나 --eval 이 필요함")
    t, cqs = Tools(), read_cq_table()
    t.expand = not args.no_expand
    if args.eval:
        return run_eval(t, cqs)
    it = items[args.qid]
    print(f"[{it['id']}] {it['question']}")
    rec = answer_question(it["question"], t, cqs)
    print(f"[역량 질문] {rec['cq']} ({rec['경로']})  읽은 값: {rec['읽은 값']}")
    for step in rec["조회"]:
        print(f"[조회] {step['종류']} {step['조회']} -> {step['행 수']}행")
    print(f"[답 품목] {rec['답 품목']} {rec['답 값'] or ''}\n[근거 청크] {rec['근거 청크']}\n\n{rec['답']}\n\n({rec['걸린 시간(초)']}초, LLM {rec['LLM 호출']}번)")
    exp, got, ok = judge(it, rec)
    print(f"[채점] 기대 {exp} / 결과 {got} -> {'맞음' if ok else '틀림'}")


if __name__ == "__main__":
    main()
