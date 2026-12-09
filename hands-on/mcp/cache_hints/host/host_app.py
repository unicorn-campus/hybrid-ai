"""호스트앱 백엔드 — 사용자 세션마다 MCP Client를 하나씩 살려 두기

구조
  프론트엔드(브라우저) ──HTTP──> 호스트앱 백엔드(이 파일, FastAPI) ──MCP──> MCP 서버(drug_server.py)

호스트앱이 캐시를 위해 짜는 코드는 없음. 캐시는 MCP SDK의 Client가 서버 힌트(ttlMs, cacheScope)를 보고 알아서 함.
호스트앱이 할 일은 하나뿐임: **로그인한 사용자마다 Client를 하나 만들어 세션 동안 살려 두고, 세션이 끝나면 닫기.**

  - 좋은 방식(/api/...)       : 세션의 Client를 꺼내 씀 → Client 안의 캐시가 살아 있어 다시 묻지 않음
  - 비교용 방식(/api/naive/...): 요청마다 Client를 새로 만들고 닫음 → 캐시도 매번 사라져 늘 서버로 감

[실행 방법] (hands-on/mcp 폴더에서. 터미널 B. MCP 서버를 먼저 켜 둘 것)
  python cache_hints/host/host_app.py
  실행하면 http://127.0.0.1:8020 에서 요청을 기다림. 끌 때는 Ctrl+C.

[주소]
  POST /login                    {"user": "user-a"} → {"session_id": "..."}
  GET  /api/tools                도구 목록(세션 Client 사용). ?refresh=true 이면 캐시를 건너뛰고 새로 받음
  GET  /api/cart                 내 장바구니(세션 Client 사용)
  GET  /api/naive/tools          도구 목록(요청마다 새 Client, 비교용)
  GET  /api/naive/cart           내 장바구니(요청마다 새 Client, 비교용)
  POST /logout                   세션과 그 Client를 닫음
  GET  /sessions                 지금 열려 있는 세션 수
  세션 확인은 X-Session-Id 헤더로 함

관련 교재: 15.MCP.md 2.2.7절(캐싱 ttlMs / cacheScope)
"""

from __future__ import annotations

import secrets
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated

import anyio
import httpx2
import uvicorn
from anyio.abc import TaskGroup
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from mcp import Client
from mcp.client.streamable_http import streamable_http_client

MCP_URL = "http://127.0.0.1:8010/mcp"
HOST = "127.0.0.1"
PORT = 8020

# 로그인 흉내: 사용자 → MCP 서버용 토큰.
# 실제 서비스는 로그인할 때 인증 서버에서 사용자 토큰을 받아 세션에 보관함.
DEMO_USER_TOKENS = {"user-a": "token-user-a", "user-b": "token-user-b"}

# 이 시간 동안 요청이 없으면 세션을 닫음(Client와 그 안의 캐시도 함께 사라짐)
SESSION_IDLE_SECONDS = 300


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _make_client(token: str) -> tuple[Client, httpx2.AsyncClient]:
    """사용자 토큰을 실은 MCP Client를 만듦. cache 설정은 기본값 그대로 둠."""
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"})
    return Client(streamable_http_client(MCP_URL, http_client=http)), http


# ── 세션 하나 = 로그인한 사용자 한 명 + 그 사람의 MCP Client 하나 ─────────────
@dataclass
class UserSession:
    user: str
    client: Client
    stop: anyio.Event                       # 이 신호가 오면 Client를 닫음
    last_used: float = field(default_factory=time.monotonic)


class SessionPool:
    """사용자 세션마다 Client를 하나씩 열어 두고 관리함.

    Client는 연 작업(task)에서 닫아야 하는 규칙이 있음(anyio).
    그래서 세션마다 '전용 작업'을 하나 띄워 그 안에서 Client를 열고,
    stop 신호가 올 때까지 기다렸다가 같은 작업 안에서 닫음.
    요청 처리 함수들은 열려 있는 Client를 빌려 쓰기만 함.
    """

    def __init__(self, tg: TaskGroup) -> None:
        self._tg = tg
        self._sessions: dict[str, UserSession] = {}

    async def open(self, user: str, token: str) -> str:
        async def run_client(*, task_status=anyio.TASK_STATUS_IGNORED) -> None:
            client, http = _make_client(token)
            stop = anyio.Event()
            async with http, client:              # 여기서 MCP 서버에 연결함
                task_status.started((client, stop))
                await stop.wait()                 # 로그아웃이나 만료까지 열어 둠
            _log(f"[host] {user} 세션의 Client 닫힘")

        client, stop = await self._tg.start(run_client)
        session_id = secrets.token_urlsafe(16)
        self._sessions[session_id] = UserSession(user, client, stop)
        _log(f"[host] {user} 로그인: 세션 Client 열림")
        return session_id

    def get(self, session_id: str) -> UserSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise HTTPException(status_code=401, detail="로그인이 필요함")
        session.last_used = time.monotonic()
        return session

    def close(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is not None:
            session.stop.set()

    def close_all(self) -> None:
        for session_id in list(self._sessions):
            self.close(session_id)

    async def reap_idle(self) -> None:
        """오래 쓰지 않은 세션을 주기적으로 닫음. 닫지 않으면 연결과 캐시가 메모리에 계속 쌓임."""
        while True:
            await anyio.sleep(10)
            now = time.monotonic()
            for session_id, s in list(self._sessions.items()):
                if now - s.last_used > SESSION_IDLE_SECONDS:
                    _log(f"[host] {s.user} 세션 만료")
                    self.close(session_id)

    def __len__(self) -> int:
        return len(self._sessions)


# ── FastAPI 앱 ──────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 앱이 켜져 있는 동안 살아 있는 작업 그룹. 세션별 Client 작업이 이 안에서 돔.
    async with anyio.create_task_group() as tg:
        pool = SessionPool(tg)
        app.state.pool = pool
        tg.start_soon(pool.reap_idle)
        yield
        pool.close_all()               # 앱을 끌 때 모든 Client를 닫음
        tg.cancel_scope.cancel()


app = FastAPI(title="상비약 호스트앱", lifespan=lifespan)
SessionId = Annotated[str, Header(alias="X-Session-Id")]


class LoginRequest(BaseModel):
    user: str


@app.post("/login")
async def login(body: LoginRequest) -> dict:
    token = DEMO_USER_TOKENS.get(body.user)
    if token is None:
        raise HTTPException(status_code=401, detail="없는 사용자")
    session_id = await app.state.pool.open(body.user, token)
    return {"session_id": session_id}


@app.post("/logout")
async def logout(session_id: SessionId) -> dict:
    app.state.pool.close(session_id)
    return {"ok": True}


@app.get("/sessions")
async def sessions() -> dict:
    return {"open": len(app.state.pool)}


# 좋은 방식: 세션의 Client를 빌려 씀. 캐시 관련 코드가 없다는 점이 핵심임.
@app.get("/api/tools")
async def tools(session_id: SessionId, refresh: bool = False) -> dict:
    client = app.state.pool.get(session_id).client
    # refresh=true(화면의 새로고침 버튼)일 때만 캐시를 건너뜀. 평소에는 기본값("use")
    result = await client.list_tools(cache_mode="refresh" if refresh else "use")
    return {"tools": [t.name for t in result.tools]}


@app.get("/api/cart")
async def cart(session_id: SessionId) -> dict:
    client = app.state.pool.get(session_id).client
    result = await client.read_resource("cart://me")
    return {"cart": result.contents[0].text}


# 비교용 방식: 요청마다 Client를 새로 만들고 닫음. 동작은 맞지만 캐시 효과가 없음.
@app.get("/api/naive/tools")
async def naive_tools(session_id: SessionId) -> dict:
    user = app.state.pool.get(session_id).user
    client, http = _make_client(DEMO_USER_TOKENS[user])
    async with http, client:
        result = await client.list_tools()
    return {"tools": [t.name for t in result.tools]}


@app.get("/api/naive/cart")
async def naive_cart(session_id: SessionId) -> dict:
    user = app.state.pool.get(session_id).user
    client, http = _make_client(DEMO_USER_TOKENS[user])
    async with http, client:
        result = await client.read_resource("cart://me")
    return {"cart": result.contents[0].text}


if __name__ == "__main__":
    _log(f"[host] 호스트앱 시작: http://{HOST}:{PORT}  (MCP 서버 {MCP_URL})")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
