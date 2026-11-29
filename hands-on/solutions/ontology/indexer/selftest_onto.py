"""LLM 과 DB 없이 도는 자체 시험. 강사 코드(core_onto)와 교육생 답(my_onto.answer.py)을 함께 시험함.

시험
  1 스키마   1단계 결과가 승인된 graph_schema.json 에서 알려진 한계(믿지 말 것)를 뺀 것과 같은지
  2 분할     RAG 실습 Chroma 로 만든 추출 청크가 설계 시험의 units.json 과 글자까지 같은지(설계 시험 폴더가 있을 때)
  3 고정 입력 작은 상담, 혜택, 약관 입력으로 채우기, 걸러내기, 합치기, 검사가 뜻대로 도는지
  4 다시 돌리기 설계 시험의 LLM 응답 원문을 넣어, 설계 시험 결과(fill_results_A.json)와 노드가 같은지(설계 시험 폴더가 있을 때)
  5 같은 결과 강사 코드와 교육생 답이 4의 모든 추출 청크에서 같은 결과를 내는지

실행(이 폴더에서): ../.venv/Scripts/python.exe selftest_onto.py
"""

import copy
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core_onto  # noqa: E402

ROOT = HERE.parents[3]
TTL_DIR = ROOT / "hands-on" / "solutions" / "ontology" / "ttl"
SCHEMA_DIR = ROOT / "hands-on" / "solutions" / "ontology" / "schema"
TRIAL = ROOT / ".temp" / "onto-prompt-trial" / "design"  # 설계 시험 결과(없으면 2, 4번 시험은 건너뜀)
CHROMA_DIR = ROOT / "hands-on" / "solutions" / "rag" / "indexing" / "data" / "chroma"
EXCLUDED = {"D3-0028", "D3-0048"}

spec = importlib.util.spec_from_file_location("my_onto_answer", HERE / "my_onto.answer.py")
answer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(answer)

results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok))
    print(("통과 " if ok else "실패 ") + name + (f" — {detail}" if detail else ""), flush=True)


def without_known_limits(schema: dict, names: set) -> dict:
    """승인된 스키마에서 알려진 한계의 라벨, 속성, 관계를 뺌(비교용)."""
    s = copy.deepcopy(schema)
    s["node_types"] = [n for n in s["node_types"] if n["label"] not in names]
    for n in s["node_types"]:
        n["properties"] = [p for p in n["properties"] if p["name"] not in names]
    s["relationship_types"] = [r for r in s["relationship_types"] if r["label"] not in names]
    s["patterns"] = [p for p in s["patterns"] if not (set(p) & names)]
    s["constraints"] = [c for c in s["constraints"] if c["node_type"] not in names and not (set(c["property_names"]) & names)]
    return s


def node_sig(node: dict, drop: set) -> str:
    props = {k: v for k, v in node["properties"].items() if k not in drop}
    return node["label"] + json.dumps(props, ensure_ascii=False, sort_keys=True, default=str)


def main() -> int:
    onto = core_onto.Ontology(TTL_DIR, SCHEMA_DIR)
    limits = set(onto.distrusted_names())

    # 1 스키마
    schemas = {}
    for doc in onto.docs():
        approved = json.loads((SCHEMA_DIR / "doc" / doc / "graph_schema.json").read_text(encoding="utf-8"))
        schemas[doc] = core_onto.build_doc_schema(onto, doc)
        check(f"1 스키마 {doc}: 승인본에서 알려진 한계를 뺀 것과 같음", schemas[doc] == without_known_limits(approved, limits))
        check(f"1 스키마 {doc}: 교육생 답이 같은 스키마를 냄", answer.build_doc_schema(onto, doc) == schemas[doc])
    check("1 알려진 한계 4개를 읽음", limits == {"AvoidRequest", "HAS_AVOID_REQUEST", "accepted", "avoid_text"}, str(sorted(limits)))

    # 2 분할
    units_by_id = {}
    if TRIAL.exists() and (CHROMA_DIR / "chroma.sqlite3").exists():
        import chromadb
        import core_common
        got = chromadb.PersistentClient(path=str(CHROMA_DIR)).get_collection("card_docs").get(include=["documents", "metadatas"])
        rows = sorted(({"chroma_id": i, "text": t, "metadata": dict(m)} for i, t, m in
                       zip(got["ids"], got["documents"], got["metadatas"]) if i not in EXCLUDED), key=lambda r: r["chroma_id"])
        units = core_onto.make_units(core_common.prepare_chunks(rows), onto)
        units_by_id = {u["unit_id"]: u for u in units}
        for doc in onto.docs():
            design = json.loads((TRIAL / "doc" / doc / "units.json").read_text(encoding="utf-8"))["units"]
            mine = {u["unit_id"]: u for u in units if u["doc"] == doc}
            same = sum(1 for d in design if d["unit_id"] in mine and mine[d["unit_id"]]["text_hash"] == d["text_sha256"]
                       and mine[d["unit_id"]]["item_key"] == d["item_key"] and mine[d["unit_id"]]["body"] == d["body"])
            check(f"2 분할 {doc}: 설계 시험 추출 청크와 같음", same == len(design) == len(mine), f"{same}/{len(design)}, 내 것 {len(mine)}")
    else:
        print("건너뜀 2 분할(설계 시험 폴더나 Chroma 없음)")

    # 3 고정 입력
    meta = {"record_id": "C-20260101-001", "consult_date": "2026-01-01", "channel": "전화",
            "member_pseudo_id": "m_0123456789abcdef", "source": "D3_S01_신규가입_상담이력_합성.txt", "chroma_id": "X"}
    name = next(iter(onto.tables[str(core_onto.CARD.CardNameTable)]["pairs"]))
    text = f"[상담ID] C-20260101-001\n[상담주제] 혜택 문의\n고객: {name} 카드 혜택 알려 주세요. 지난번 C-20251201-009 상담 이어서요."
    unit = {"unit_id": "X#01", "doc": "consult_log", "chunk_id": "c1", "kind": "consult_record", "body": True,
            "item_key": "C-20260101-001", "text": text, "meta": meta}
    llm_raw = json.dumps({
        "nodes": [{"id": "0", "label": "Consultation", "properties": {"record_id": "틀린값"}},
                  {"id": "1", "label": "CustomerRequest", "properties": {"request_text": "혜택 알려 주세요", "owner_record_id": "엉뚱"}},
                  {"id": "2", "label": "CustomerRequest", "properties": {"owner_record_id": "엉뚱"}},
                  {"id": "3", "label": "AvoidRequest", "properties": {"avoid_text": "전화 금지"}}],
        "relationships": [{"start_node_id": "0", "end_node_id": "1", "type": "HAS_REQUEST", "properties": {}},
                          {"start_node_id": "0", "end_node_id": "3", "type": "HAS_AVOID_REQUEST", "properties": {}}]},
        ensure_ascii=False)
    out = {label: core_onto.process_unit(mod, onto, "consult_log", copy.deepcopy(unit), schemas["consult_log"], llm_raw)
           for label, mod in (("강사", core_onto), ("답", answer))}
    r = out["강사"]
    labels = Counter(n["label"] for n in r["nodes"])
    rels = Counter(x["type"] for x in r["relationships"])
    cons = [n for n in r["nodes"] if n["label"] == "Consultation" and ":ref:" not in n["id"]]
    check("3 상담: 채우는 단계가 상담, 회원, 주제, 카드상품 노드를 만듦",
          labels["Consultation"] == 2 and labels["Member"] == 1 and labels["Topic"] == 1 and labels["CardProduct"] >= 1, str(dict(labels)))
    check("3 상담: LLM 이 만든 상담 노드는 버리고 값은 메타데이터로 채움", cons and cons[0]["properties"]["record_id"] == meta["record_id"]
          and cons[0]["properties"].get("customer_segment") == "신규 가입", str(cons[0]["properties"] if cons else None))
    check("3 상담: 버린 노드의 관계를 채운 노드로 옮김(HAS_REQUEST)", rels["HAS_REQUEST"] == 1, str(dict(rels)))
    check("3 상담: 요청의 딸린 상담 번호를 메타데이터로 고쳐 넣음",
          [n["properties"].get("owner_record_id") for n in r["nodes"] if n["label"] == "CustomerRequest"] == [meta["record_id"]])
    check("3 걸러내기: 요청 글이 빠진 요청 노드는 지움(pruneIfMissing)", labels["CustomerRequest"] == 1)
    check("3 알려진 한계: 피해 달라는 안내 노드와 관계가 남지 않음", labels["AvoidRequest"] == 0 and rels["HAS_AVOID_REQUEST"] == 0)
    check("3 앞 상담 번호 식: 다른 상담 번호로 CONTINUES_FROM 과 키만 있는 노드", rels["CONTINUES_FROM"] == 1 and
          any(":ref:" in n["id"] and n["properties"] == {"record_id": "C-20251201-009"} for n in r["nodes"]))
    check("3 상담 고정 입력: 교육생 답이 같은 결과", json.dumps(out["강사"], sort_keys=True, default=str)
          == json.dumps(out["답"], sort_keys=True, default=str))

    # 3 혜택: 대표 이름 단계, 합치기, 검사
    bmeta = {"card_id": "D2-C001", "card_name": "한빛 시험", "chroma_id": "Y"}
    bunits = [{"unit_id": f"Y#0{i}", "doc": "benefit_guide", "chunk_id": f"b{i}", "kind": "benefit_item", "body": True,
               "item_key": f"D2-C001-B0{i}", "text": f"D2-C001-B0{i} | 시험 혜택 {i}\n대상: 가상 편의점 업종", "meta": bmeta}
              for i in (1, 2)]
    braw = json.dumps({"nodes": [{"id": "0", "label": "BenefitItem", "properties": {"benefit_method": "할인", "rate_percent": 5}},
                                 {"id": "1", "label": "TargetCategory", "properties": {"category_name": "가상 편의점 업종"}}],
                       "relationships": [{"start_node_id": "0", "end_node_id": "1", "type": "TARGETS_CATEGORY", "properties": {}}]})
    bres = [core_onto.process_unit(core_onto, onto, "benefit_guide", u, schemas["benefit_guide"], braw) for u in bunits]
    merged = core_onto.merge_doc(core_onto, onto, "benefit_guide", bres)
    ml = Counter(n["label"] for n in merged["nodes"])
    cats = [n["props"]["category_name"] for n in merged["nodes"] if n["label"] == "TargetCategory"]
    check("3 합치기: 카드상품 1개, 혜택 항목 2개, 대상 업종은 대표 이름 '편의점' 하나로 모임",
          ml == Counter({"BenefitItem": 2, "CardProduct": 1, "TargetCategory": 1}) and cats == ["편의점"], f"{dict(ml)} {cats}")
    check("3 채우기: 혜택 이름을 항목 키 줄 식으로 읽음", sorted(n["props"].get("benefit_name") for n in merged["nodes"]
                                                   if n["label"] == "BenefitItem") == ["시험 혜택 1", "시험 혜택 2"])
    v = core_onto.check_doc(onto, "benefit_guide", merged)
    check("3 검사: 올바른 혜택 그래프는 위반 0건", v["violations"] == 0, str(v["by_rule"]))
    broken = copy.deepcopy(merged)
    for n in broken["nodes"]:
        if n["label"] == "BenefitItem":
            n["props"]["benefit_id"] = "D2-C999-B01"
    v2 = core_onto.check_doc(onto, "benefit_guide", broken)
    v3 = answer.check_doc(onto, "benefit_guide", broken)
    check("3 검사: 항목 키 앞 일곱 글자가 상품 키와 다르면 위반(SPARQL 제약)", v2["violations"] >= 2 and any("SPARQL" in k for k in v2["by_rule"]),
          str(v2["by_rule"]))
    check("3 검사: 교육생 답이 같은 위반을 셈", v2 == v3)

    # 3 약관: LLM 없이 채움
    runit = {"unit_id": "Z#01", "doc": "regulation", "chunk_id": "r1", "kind": "article", "body": True, "item_key": "제16조의2",
             "text": "제2장 거래\n제16조의2(할부 거래의 철회)\n① 회원은 ...", "meta": {"chroma_id": "Z"}}
    rres = core_onto.process_unit(core_onto, onto, "regulation", runit, schemas["regulation"], None)
    check("3 약관: LLM 없이 조항 번호와 제목을 채움", [n["properties"] for n in rres["nodes"]]
          == [{"clause_no": "제16조의2", "clause_title": "할부 거래의 철회"}], str(rres["nodes"]))

    # 4, 5 다시 돌리기
    if TRIAL.exists() and units_by_id:
        trial = json.loads((TRIAL / "test" / "fill_results_A.json").read_text(encoding="utf-8"))["docs"]
        drop = {"accepted"}
        total = same_units = same_answer = 0
        diffs = []
        for doc in onto.docs():
            raws = {}
            if onto.llm_extraction(doc):
                calls = [json.loads(x) for x in (TRIAL / "doc" / doc / "fill_calls.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
                contents = {json.loads(x)["seq"]: json.loads(x)["content"] for x in
                            (TRIAL / "doc" / doc / "fill_raw.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()}
                for c in calls:
                    if c.get("run") == "A" and c.get("success"):
                        raws[c["unit_id"]] = contents[c["seq"]]
            for uid, info in trial[doc].items():
                unit = units_by_id[uid]
                mine = core_onto.process_unit(core_onto, onto, doc, copy.deepcopy(unit), schemas[doc], raws.get(uid))
                theirs_nodes = [n for n in info["nodes"] if n["label"] not in limits]
                for n in mine["nodes"]:  # 4단계의 대표 이름 단계까지 적용해 설계 시험 결과(canonicalize 뒤)와 견줌
                    core_onto.merge_key(onto, n, onto.shape(doc, n["label"]))
                a = Counter(node_sig(n, drop) for n in mine["nodes"])
                b = Counter(node_sig(n, drop) for n in theirs_nodes)
                ra = Counter(x["type"] for x in mine["relationships"])
                rb = Counter(x["type"] for x in info["relationships"] if x["type"] not in limits)
                total += 1
                if a == b and ra == rb:
                    same_units += 1
                elif len(diffs) < 5:
                    diffs.append(f"{uid}: 내 것만 {list((a - b).elements())[:2]} 설계만 {list((b - a).elements())[:2]} 관계 {dict(ra - rb)} {dict(rb - ra)}")
                alt = core_onto.process_unit(answer, onto, doc, copy.deepcopy(unit), schemas[doc], raws.get(uid))
                for n in alt["nodes"]:
                    answer.merge_key(onto, n, onto.shape(doc, n["label"]))
                same_answer += json.dumps(alt, sort_keys=True, default=str) == json.dumps(
                    {**mine, "nodes": mine["nodes"]}, sort_keys=True, default=str)
        check("4 다시 돌리기: 설계 시험 결과와 노드와 관계가 같은 추출 청크", same_units == total, f"{same_units}/{total}; " + " | ".join(diffs))
        check("5 같은 결과: 교육생 답이 강사 코드와 같은 추출 청크", same_answer == total, f"{same_answer}/{total}")
    else:
        print("건너뜀 4, 5 다시 돌리기(설계 시험 폴더 없음)")

    failed = [n for n, ok in results if not ok]
    print(f"\n자체 시험: {len(results) - len(failed)}/{len(results)} 통과" + (f", 실패 {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
