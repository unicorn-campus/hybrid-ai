"""캐시 힌트 MCP 서버 — 서버는 cache_hints만 정하면 됨

MCP 2026-07-28은 목록과 읽기 결과에 캐시 힌트 두 개를 붙임.
  - ttlMs      : 이 결과를 몇 밀리초 동안 다시 써도 되는지(유효 시간)
  - cacheScope : public(모든 사용자가 같이 써도 됨) 또는 private(그 인증 정보로만 다시 씀)

이 서버는 MCPServer(cache_hints=...) 한 줄로 메서드별 힌트를 정함.
도구 함수나 리소스 함수 안에는 캐시 관련 코드가 하나도 없음.

[실행 방법] (hands-on/mcp 폴더에서. 터미널 A)
  python cache_hints/server/drug_server.py
  실행하면 http://127.0.0.1:8010/mcp 에서 요청을 기다리며 멈춰 있음. 끌 때는 Ctrl+C.

[이 서버가 가진 것]
  도구 1개    : search_drug(상비약 효능 찾기)            → tools/list 힌트: 60초, public
  리소스 1개  : cart://me(로그인한 사용자의 장바구니)     → resources/read 힌트: 5초, private
  확인용 주소 : GET /stats(서버가 실제로 처리한 횟수)      → 실습 결과를 숫자로 보려고 둔 것

[사용자 구분]
  호스트앱은 사용자마다 자기 토큰(Authorization: Bearer ...)을 실어 접속함.
  서버는 토큰을 확인해 누구인지 알아내고, 장바구니를 그 사람 것으로 돌려줌.
  실습용이라 토큰은 아래 DEMO_TOKENS 표에 고정해 둠. 실제 서비스는 인증 서버가 발급한 토큰을 검증함.

관련 교재: 15.MCP.md 2.2.7절(캐싱 ttlMs / cacheScope)
"""

from __future__ import annotations

import sys
from collections import Counter

from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp.server import CacheHint
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

HOST = "127.0.0.1"
PORT = 8010
MCP_PATH = "/mcp"

# 실습용 토큰 표: 토큰 → 사용자. 호스트앱(host_app.py)도 같은 값을 씀.
DEMO_TOKENS = {"token-user-a": "user-a", "token-user-b": "user-b"}

# 이 MCP 서버의 주소. 토큰이 이 서버용으로 발급되었는지 확인할 때 씀
RESOURCE_URL = f"http://{HOST}:{PORT}{MCP_PATH}"

# 사용자별 장바구니(사용자마다 다른 데이터라서 private으로 내보냄)
CARTS = {"user-a": "타이레놀 1개, 판콜 1개", "user-b": "베아제 2개"}

# 서버가 실제로 처리한 횟수. 키는 "메서드 사용자" 모양(예: "tools/list user-a")
served: Counter[str] = Counter()


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# 토큰 확인기. MCP 요청마다 Authorization 헤더의 토큰을 받아 누구인지 돌려줌.
# None을 돌려주면 SDK가 401(인증 실패)로 거절함.
class DemoTokenVerifier:
    async def verify_token(self, token: str) -> AccessToken | None:
        user = DEMO_TOKENS.get(token)
        if user is None:
            return None
        # resource: 이 토큰을 어느 서버용으로 발급했는지. 실습 토큰은 모두 이 서버용임
        return AccessToken(token=token, client_id="host-app", scopes=["drug"],
                           subject=user, resource=RESOURCE_URL)


def _current_user() -> str:
    token = get_access_token()  # 지금 처리 중인 요청의 토큰 정보
    return token.subject if token and token.subject else "unknown"


class DrugServer(MCPServer):
    # tools/list는 SDK가 알아서 처리하지만, 처리 횟수를 세려고 한 번 감쌈. 캐시와는 상관없는 코드임.
    async def list_tools(self):
        user = _current_user()
        served[f"tools/list {user}"] += 1
        _log(f"[drug] tools/list 처리 ({user})")
        return await super().list_tools()


mcp = DrugServer(
    "DrugServer",
    instructions="상비약 효능과 내 장바구니를 알려 주는 학습용 서버",
    # ── 캐시 힌트: 이 서버가 캐시를 위해 하는 일은 이 표가 전부임 ──
    cache_hints={
        # 도구 목록은 누가 물어도 같으므로 public, 자주 안 바뀌므로 60초
        "tools/list": CacheHint(ttl_ms=60_000, scope="public"),
        # 장바구니는 사용자마다 다르므로 private, 실습에서 만료를 보려고 5초로 짧게 둠
        "resources/read": CacheHint(ttl_ms=5_000, scope="private"),
    },
    # 토큰 인증 설정. issuer_url은 토큰을 발급하는 인증 서버 주소(실습에서는 형식만 맞춘 값)
    token_verifier=DemoTokenVerifier(),
    auth=AuthSettings(
        issuer_url=f"http://{HOST}:{PORT}",
        resource_server_url=RESOURCE_URL,
        validate_token_resource=True,  # 다른 서버용으로 발급된 토큰은 거절함
    ),
)


@mcp.tool()
def search_drug(name: str) -> str:
    """상비약 이름으로 효능을 찾음."""
    effects = {"타이레놀": "해열, 진통", "판콜": "감기 증상 완화", "베아제": "소화 불량 완화"}
    return f"{name}: {effects.get(name, '정보 없음')}"


@mcp.resource("cart://me")
def my_cart() -> str:
    """로그인한 사용자의 장바구니."""
    user = _current_user()
    served[f"resources/read {user}"] += 1
    _log(f"[drug] resources/read 처리 ({user})")
    return CARTS.get(user, "(비어 있음)")


# 실습 결과 확인용 주소. MCP 기능이 아니라 처리 횟수를 보여 주는 일반 웹 주소임.
@mcp.custom_route("/stats", methods=["GET"])
async def stats(request: Request) -> JSONResponse:
    return JSONResponse(dict(served))


if __name__ == "__main__":
    _log(f"[drug] MCP 서버 시작: http://{HOST}:{PORT}{MCP_PATH}  (끄려면 Ctrl+C)")
    mcp.run(transport="streamable-http", host=HOST, port=PORT, streamable_http_path=MCP_PATH)
