"""프론트엔드 흉내 — 사용자 두 명이 호스트앱에 요청을 보내고, MCP 서버가 실제로 일한 횟수를 셈

브라우저 대신 이 스크립트가 호스트앱(host_app.py)에 HTTP 요청을 보냄.
각 단계가 끝날 때마다 MCP 서버의 /stats를 읽어, 그 단계에서 서버까지 간 요청 수(+n)를 보여 줌.
+0 이면 호스트앱 안의 Client 캐시에서 꺼냈다는 뜻임.

[실행 방법] (hands-on/mcp 폴더에서. 터미널 C. MCP 서버와 호스트앱을 먼저 켜 둘 것)
  python cache_hints/frontend/frontend_sim.py
  중간에 장바구니 유효 시간(5초)이 지나기를 기다리므로 10초쯤 걸림.

[단계]
  ① ~ ③  세션 Client: 같은 사용자의 반복 요청은 캐시에서 꺼냄, 다른 사용자는 자기 것을 따로 받음
  ④ ~ ⑥  장바구니(private, 5초): 사용자마다 다른 내용, 5초가 지나면 다시 받음
  ⑦      새로고침 버튼: refresh=true 이면 캐시를 건너뜀
  ⑧      비교용: 요청마다 새 Client를 만들면 3번 모두 서버로 감
  ⑨      로그아웃: 세션과 Client가 닫히고, 같은 세션 ID로는 더 이상 못 씀

관련 교재: 15.MCP.md 2.2.7절(캐싱 ttlMs / cacheScope)
"""

from __future__ import annotations

import time
from collections import Counter

import httpx2

HOST_URL = "http://127.0.0.1:8020"
STATS_URL = "http://127.0.0.1:8010/stats"


def server_counts() -> Counter[str]:
    return Counter(httpx2.get(STATS_URL).json())


def step(title: str, action) -> None:
    """action을 실행하고, 그동안 MCP 서버가 처리한 요청 수를 보여 줌."""
    before = server_counts()
    shown = action()
    diff = server_counts() - before
    total = sum(diff.values())
    detail = ", ".join(f"{k} {v}번" for k, v in sorted(diff.items())) or "서버에 안 감"
    print(f"{title}  →  MCP 서버 +{total}  [{detail}]")
    if shown:
        print(f"{'':<6}응답: {shown}")


def main() -> None:
    http = httpx2.Client(base_url=HOST_URL, timeout=30)

    def login(user: str) -> dict:
        sid = http.post("/login", json={"user": user}).json()["session_id"]
        return {"X-Session-Id": sid}

    a = login("user-a")
    b = login("user-b")
    print(f"로그인 완료: user-a, user-b (열린 세션 {http.get('/sessions').json()['open']}개)\n")

    get = lambda path, who: http.get(path, headers=who).json()  # noqa: E731

    step("① A 도구 목록", lambda: get("/api/tools", a))
    step("② A 도구 목록 2번 더", lambda: [get("/api/tools", a) for _ in range(2)] and None)
    step("③ B 도구 목록", lambda: get("/api/tools", b) and None)
    step("④ A 장바구니 2번", lambda: [get("/api/cart", a) for _ in range(2)][-1])
    step("⑤ B 장바구니", lambda: get("/api/cart", b))

    print(f"{'':<6}… 장바구니 유효 시간(5초)이 지나기를 기다림")
    time.sleep(5.5)
    step("⑥ 5.5초 뒤 A 장바구니, A 도구 목록", lambda: (get("/api/cart", a), get("/api/tools", a)) and None)
    step("⑦ A 새로고침 버튼(refresh=true)", lambda: get("/api/tools?refresh=true", a) and None)
    step("⑧ 비교용: 요청마다 새 Client로 3번", lambda: [get("/api/naive/tools", a) for _ in range(3)] and None)

    def logout_and_retry() -> str:
        http.post("/logout", headers=a)
        r = http.get("/api/tools", headers=a)
        return f"로그아웃 뒤 같은 세션으로 요청 → {r.status_code} {r.json()['detail']}"

    step("⑨ A 로그아웃", logout_and_retry)
    print(f"\n열린 세션 {http.get('/sessions').json()['open']}개 (B만 남음)")
    http.post("/logout", headers=b)


if __name__ == "__main__":
    main()
