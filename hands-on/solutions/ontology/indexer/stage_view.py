"""--until 옵션의 단계별 결과 보기(제공 파일, 읽지 않아도 됨).

단계 순서(KG 트랙): o1 스키마 → k1 추출 청크 → k2 LLM 추출 → o2 채우기 → o3 걸러내기 → o4 합치기 → o5 검사
                    → k4 적재 → k6 설명 임베딩 → k8 커뮤니티 요약
검색엔진 트랙: s1 임베딩 → s2 키워드 분석 → s3 적재
o1 ~ o5 가 교육생 실습(my_onto.py)의 핵심 5단계임. 멈춘 단계의 결과는 data/generations/{세대}/stages/{단계}.json 에 남김.
"""

import json
import os
from pathlib import Path

KG_STEPS = ["O1", "K1", "K2", "O2", "O3", "O4", "O5", "K4", "K6", "K8"]
SEARCH_STEPS = ["S1", "S2", "S3"]
TRACK_NAME = {"kg": "KG 구축", "search": "검색엔진 인덱싱"}
STEP_NAME = {"O1": "1단계 스키마 만들기", "K1": "추출 청크 나누기", "K2": "LLM 추출", "O2": "2단계 채우기",
             "O3": "3단계 걸러내기", "O4": "4단계 합치기", "O5": "5단계 검사", "K4": "Neo4j 적재",
             "K6": "설명 임베딩", "K8": "커뮤니티 요약", "S1": "청크 임베딩", "S2": "키워드 분석", "S3": "검색엔진 적재"}


def parse_until(value: str | None) -> dict | None:
    """--until 값을 {"step": "O2", "track": "kg"} 꼴로 바꿈. 모르는 값이면 안내하고 끝냄."""
    if value is None:
        return None
    step = value.strip().upper()
    if step in KG_STEPS:
        return {"step": step, "track": "kg"}
    if step in SEARCH_STEPS:
        return {"step": step, "track": "search"}
    raise SystemExit(f"--until 값을 모름: {value}. 쓸 수 있는 값: {', '.join(s.lower() for s in KG_STEPS + SEARCH_STEPS)}")


class StageReporter:
    """--until 이 가리키는 단계에서 결과를 화면에 보여 주고 파일로 남김. --until 이 없으면 아무것도 하지 않음."""

    def __init__(self, until: dict | None, gen_dir: Path, base_dir: Path, log) -> None:
        self.until, self.gen_dir, self.base_dir, self.log = until, Path(gen_dir), Path(base_dir), log

    def done(self, step: str, make_view) -> bool:
        """이 단계가 멈출 단계면 make_view()가 돌려준 {"lines": [...], "data": {...}}를 보여 주고 저장한 뒤 True."""
        if not self.until or self.until["step"] != step:
            return False
        view = make_view()
        path = self.gen_dir / "stages" / f"{step}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(view.get("data", {}), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        os.replace(temp, path)
        self.log(f"=== --until {step.lower()}: {STEP_NAME[step]} 결과 ===")
        for line in view.get("lines", []):
            self.log("      " + line)
        self.log(f"      자세한 결과: {path.relative_to(self.base_dir).as_posix()}")
        self.log("      ④ 검증과 ⑤ 게시는 하지 않았음(활성 세대는 그대로)")
        return True


def short(value, limit: int = 60) -> str:
    text = str(value).replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def node_line(node: dict) -> str:
    props = ", ".join(f"{k}={short(v, 30)}" for k, v in sorted(node.get("properties", node.get("props", {})).items()))
    return f"{node['label']}({props})"
