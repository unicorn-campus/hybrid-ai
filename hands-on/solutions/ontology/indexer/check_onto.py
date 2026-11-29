"""만든 그래프 확인 도구(읽기만 함): 라벨과 관계 수, 그리고 원천을 넘어가는 길 몇 개를 Neo4j 에서 직접 셈.

실행(이 폴더에서):
  ../.venv/Scripts/python.exe check_onto.py                       활성 세대
  ../.venv/Scripts/python.exe check_onto.py --generation {세대 ID}  다른 세대(표본 실행 등)
"""

import argparse

import index_onto as main  # 설정값과 접속 도구를 함께 씀(실행은 하지 않음)
from core_common import CHUNK_LABEL, ENTITY_LABEL

PATHS = [
    ("상담이 말한 카드상품의 혜택 항목(CQ-17 길)",
     "MATCH (c:Consultation {generation: $g})-[:MENTIONS_PRODUCT]->(p:CardProduct)-[:OFFERS_BENEFIT]->(b:BenefitItem) "
     "RETURN c.record_id AS a, p.product_name AS b, b.benefit_name AS c"),
    ("회원별 상담 수(CP-04 같은 회원 상담 묶기)",
     "MATCH (c:Consultation {generation: $g})-[:ABOUT_MEMBER]->(m:Member) "
     "RETURN m.member_pseudo_id AS a, count(c) AS b, collect(c.record_id)[0..3] AS c"),
    ("혜택 대상 업종별 혜택 항목 수(CQ-11 길)",
     "MATCH (b:BenefitItem {generation: $g})-[:TARGETS_CATEGORY]->(t:TargetCategory) "
     "RETURN t.category_name AS a, count(b) AS b, collect(b.benefit_id)[0..3] AS c ORDER BY b DESC"),
    ("앞 상담에서 이어진 상담(CONTINUES_FROM)",
     "MATCH (c:Consultation {generation: $g})-[:CONTINUES_FROM]->(p:Consultation) "
     "RETURN c.record_id AS a, p.record_id AS b, p.consult_date IS NOT NULL AS c"),
]


def run(args) -> None:
    active = main.read_active()
    generation = args.generation or (active or {}).get("generation")
    if not generation:
        raise SystemExit("활성 세대가 없음: --generation 으로 세대 ID 를 줌")
    driver = main.neo4j_driver()
    counts = main.graph_counts(driver, generation)
    print(f"세대 {generation}")
    print(f"  라벨({ENTITY_LABEL})별: {counts['labels']}")
    print(f"  관계별: {counts['relationships']}")
    print(f"  청크 노드({CHUNK_LABEL}): {len(counts['chunk_ids'])}개")
    for title, query in PATHS:
        records, _, _ = driver.execute_query(query, g=generation)
        print(f"- {title}: {len(records)}줄")
        for record in records[: args.top]:
            print(f"    {record['a']} | {record['b']} | {record['c']}")
    driver.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="온톨로지 그래프 확인(읽기 전용)")
    parser.add_argument("--generation", default=None, help="세대 ID(없으면 활성 세대)")
    parser.add_argument("--top", type=int, default=3, help="길마다 보여 줄 줄 수")
    run(parser.parse_args())
