"""온톨로지 검색 자체 시험(LLM, DB, 검색엔진 없음). 승인본 Turtle 만 읽음.

  ../.venv/Scripts/python.exe selftest_search.py                      강사 코드 시험 + 강사 답 파일과 결과 비교
  ../.venv/Scripts/python.exe selftest_search.py --file my_search.py  교육생 파일도 강사 코드와 결과 비교
"""

import argparse
import hashlib
import importlib.util
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent / "indexer"))
sys.path.insert(0, str(BASE_DIR))
sys.stdout.reconfigure(encoding="utf-8")

import core_onto  # noqa: E402
import core_search as core  # noqa: E402

FUNCS = ["cq_choices", "crossing_points", "cross", "allowed_columns", "check_sql", "build_select", "relation_steps",
         "known_limit_anchors"]
RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"[{'통과' if ok else '실패'}] {name}" + (f" — {detail}" if detail and not ok else ""))


def load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem.replace(".", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def outputs(mod, onto, paths) -> dict:
    """한 모듈의 핵심 8함수를 고정 입력으로 모두 돌린 결과(비교용)."""
    out = {"cq_choices": mod.cq_choices(onto, paths)}
    choices = {c["cq"]: c for c in out["cq_choices"]}
    out["crossing_points"] = {cq: mod.crossing_points(onto, cq) for cq in paths}
    points = {p["id"]: p for ps in out["crossing_points"].values() for p in ps}
    samples = {"값 같음": ["D2-C012"], "변환 규칙": ["M-1042", "M-3001", "M-5001"],
               "맞추기 표": ["한빛 모아생활 카드", "한빛 가족돌봄", "없는 카드"]}
    out["cross"] = {pid: [mod.cross(onto, p, v) for v in samples[p["kind"]]] for pid, p in points.items()}
    rdb_classes = sorted({c for ch in choices.values() for c in ch["classes"]})
    out["allowed_columns"] = {cq: mod.allowed_columns(onto, ch["classes"]) for cq, ch in choices.items()}
    allowed = mod.allowed_columns(onto, rdb_classes)
    out["check_sql"] = [mod.check_sql(s, allowed) for s in SQL_CASES]
    out["build_select"] = mod.build_select("app.customer_cards", ["product_id", "annual_fee"], 50)
    out["relation_steps"] = {f"{cq}:{c}": mod.relation_steps(onto, ch, c)
                             for cq, ch in choices.items() for c in set(ch["classes"]) | {"Member", "CardProduct"}}
    out["known_limit_anchors"] = {cq: mod.known_limit_anchors(onto, cq) for cq in paths}
    return out


SQL_CASES = [
    "SELECT month, SUM(approved_amount) AS amt FROM app.monthly_usage GROUP BY month ORDER BY month",
    "SELECT m.month, SUM(m.approved_amount) AS amt FROM app.monthly_usage m WHERE m.month IN ('2026-03') GROUP BY m.month",
    "SELECT category, SUM(approved_amount) AS amt FROM app.merchant_usage GROUP BY category",
    "DELETE FROM app.monthly_usage",
    "SELECT * FROM app.customer_cards",
    "SELECT card_id FROM app_internal.customer_cards_full",
    "SELECT secret FROM app.monthly_usage",
    "SELECT month FROM app.monthly_usage; DROP TABLE x",
    "SELECT set_config('app.member_id', 'M-0001', false)",
    "SELECT month FROM app.monthly_usage -- 주석",
    "SELECT product_id INTO t FROM app.customer_cards",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", help="강사 코드와 결과를 견줄 교육생 파일(예: my_search.py)")
    args = ap.parse_args()
    onto = core_onto.Ontology(BASE_DIR.parent / "ttl", BASE_DIR.parent / "schema")
    paths = core.read_cq_paths(BASE_DIR.parent / "schema")
    teacher = outputs(core, onto, paths)
    choices = {c["cq"]: c for c in teacher["cq_choices"]}

    print("── 1. 온톨로지 읽기")
    check("역량 질문 20개를 md 표에서 읽음", len(paths) == 20, str(len(paths)))
    check("지식 경로는 다섯 가지", {c["path"] for c in choices.values()} ==
          {"문서 검색", "문서 간 연결", "전체 모음", "DB 조회", "DB와 문서의 조합"})
    check("모든 역량 질문(CQ-09 제외)에 클래스가 하나 이상", all(c["classes"] for q, c in choices.items() if q != "CQ-09"))
    check("CQ-16 은 연결 지점 CP-01, CQ-17 은 CP-02, CQ-18 은 CP-03",
          choices["CQ-16"]["points"] == ["CP-01"] and choices["CQ-17"]["points"] == ["CP-02"]
          and choices["CQ-18"]["points"] == ["CP-03"])
    kinds = {p["id"]: p["kind"] for ps in teacher["crossing_points"].values() for p in ps}
    check("연결 지점 다섯 개와 식별 규칙", kinds == {"CP-01": "값 같음", "CP-02": "맞추기 표", "CP-03": "변환 규칙",
                                         "CP-04": "값 같음", "CP-05": "맞추기 표"}, str(kinds))

    print("── 2. 연결 지점 변환")
    expect = "m_" + hashlib.sha256(b"M-1042").hexdigest()[:16]
    check("CP-03 회원 키 → 상담 쪽 회원 표시(식은 Turtle 의 card:rule)", teacher["cross"]["CP-03"][0] == expect,
          str(teacher["cross"]["CP-03"]))
    check("CP-03 결과가 평가셋 filters 의 표시와 같음(M-1042)", teacher["cross"]["CP-03"][0] == "m_59853c3d8e1e3c25")
    check("CP-02 카드 이름 → 상품 키(' 카드' 떼고 표와 전체 일치), 없는 이름은 None",
          teacher["cross"]["CP-02"] == ["D2-C001", "D2-C021", None], str(teacher["cross"]["CP-02"]))
    check("CP-05 표에 카드 이름을 넣으면 None(출발 값은 업종 코드)", teacher["cross"]["CP-05"] == [None, None, None])
    p5 = next(p for ps in teacher["crossing_points"].values() for p in ps if p["id"] == "CP-05")
    food = core.cross(onto, p5, "식비")
    check("CP-05 업종 코드 식비 → 문서 업종 낱말 여럿(승인 줄만)", isinstance(food, list) and "마트" in food
          and "하루상점" not in food, str(food))
    check("CQ-20 은 연결 지점 CP-05, 길은 DB와 문서의 조합", choices["CQ-20"]["points"] == ["CP-05"]
          and choices["CQ-20"]["path"] == "DB와 문서의 조합", str(choices.get("CQ-20")))

    print("── 3. 조회 매핑과 조회문 걸러 내기")
    cols = teacher["allowed_columns"]
    check("CQ-13 은 app.monthly_usage 의 집계 열을 씀", {"month", "approved_amount", "transaction_count"}
          <= set(cols["CQ-13"].get("app.monthly_usage", {})))
    check("내부 뷰(app_internal.*)의 키는 조회에 쓰지 않음",
          not any(v.startswith("app_internal") for c in cols.values() for v in c))
    check("문서 질문(CQ-01)에는 쓸 뷰가 없음", cols["CQ-01"] == {})
    want = [None, None, None, "SELECT", "*", "뷰", "열", "문장", "쓰기", "문장", "쓰기"]
    got = teacher["check_sql"]
    check("조회문 11가지(통과 3, 거름 8)", all((g is None) if w is None else (g is not None and w in g)
                                         for w, g in zip(want, got)), str(got))
    check("조회문 만들기에 줄 수 제한", teacher["build_select"].endswith("LIMIT 50"))

    print("── 4. 그래프 길 찾기와 알려진 한계")
    st = teacher["relation_steps"]["CQ-17:Member"]
    check("CQ-17 은 회원 → 상담(거꾸로) → 카드상품 → 혜택 항목",
          [(s["rel"], s["forward"]) for s in st] == [("ABOUT_MEMBER", False), ("MENTIONS_PRODUCT", True),
                                                     ("OFFERS_BENEFIT", True)], str(st))
    check("CQ-08 길에 믿지 않는 관계(HAS_AVOID_REQUEST)가 없음",
          all(s["rel"] != "HAS_AVOID_REQUEST" for s in teacher["relation_steps"]["CQ-08:Member"]))
    check("CQ-12(DB 조회)는 그래프 길이 없음(RDB 관계는 그래프에 없음)", teacher["relation_steps"]["CQ-12:Member"] == [])
    kl = teacher["known_limit_anchors"]
    check("CQ-08 은 피해 달라는 안내 대신 상담 원문", kl["CQ-08"]["anchors"] == ["Consultation"], str(kl["CQ-08"]))
    check("CQ-10 은 받아들임 대신 상담사 제안의 원문", kl["CQ-10"]["anchors"] == ["AgentSuggestion"], str(kl["CQ-10"]))
    check("그 밖의 역량 질문에는 알려진 한계 없음", all(not v["items"] for q, v in kl.items() if q not in ("CQ-08", "CQ-10")))

    print("── 5. 답 확인과 평가 판정")
    ev = {"c1": {"text": "철회는 7일 이내에 요청함"}, "d1": {"text": "month | amt\n2026-03 | 1574000"}}
    check("인용한 근거에 있는 숫자는 통과", core.verify_answer(
        {"sentences": [{"text": "7일 안에 요청합니다.", "citations": ["c1"]}]}, ev) == [])
    check("인용한 근거에 없는 숫자는 걸림", len(core.verify_answer(
        {"sentences": [{"text": "14일 안에 요청합니다.", "citations": ["c1"]}]}, ev)) == 1)
    check("인용이 없는 문장은 걸림", len(core.verify_answer({"sentences": [{"text": "a", "citations": []}]}, ev)) == 1)
    item = {"answerable": True, "ground_truth": "2026년 3월 합계 1,574,000원(16건), 상담 C-20260402-002"}
    g = core.grade(item, {"status": "답변", "answer_text": "2026-03 승인 16건 1,574,000원 (C-20260402-002)"}, [])
    check("핵심 사실(숫자, 날짜, 상담 번호)을 모두 맞히면 맞음", g["auto"] == "맞음", str(g))
    g = core.grade({"answerable": False, "ground_truth": "확인 필요"}, {"status": "확인 필요"}, [])
    check("답 없음 문항은 '확인 필요'면 맞음", g["auto"] == "맞음")

    print("── 6. 강사 코드와 교육생 답의 같은 결과")
    files = [BASE_DIR / "my_search.answer.py"] + ([BASE_DIR / args.file] if args.file else [])
    for path in files:
        try:
            mine = outputs(load(path), onto, paths)
            for name in FUNCS:
                check(f"{path.name} {name}", mine[name] == teacher[name])
        except NotImplementedError as error:
            check(f"{path.name}", False, f"아직 채우지 않은 빈칸: {error}")
    print(f"\n합계: {sum(RESULTS)}/{len(RESULTS)} 통과")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
