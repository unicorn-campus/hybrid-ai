"""상비약 도우미 호스트앱(8020번 포트). CIMD를 쓰는 Public Client.

client_secret이 없음. 대신
  - client_id  : 앱 정보 문서 주소(https://appinfo/client.json). 인가 서버가 이 문서를 읽어 앱을 확인함
  - PKCE       : 인가 코드를 가로채도 code_verifier가 없으면 토큰으로 바꿀 수 없음

인가 흐름은 MCP SDK의 OAuthClientProvider가 모두 처리함. 이 앱이 하는 일은 두 가지뿐임.
  1. redirect_handler : SDK가 만든 인가 요청 주소로 브라우저를 보냄(①, ②)
  2. callback_handler : /callback 으로 돌아온 code, state, iss를 SDK에 넘김(⑦)
그다음 토큰 교환(⑧, ⑨)과 Authorization 헤더 붙이기(⑩)는 SDK가 함.

브라우저 하나 = 세션 하나 = MCP Client 하나. 세션은 쿠키(sid)로 구분함.
"""

from __future__ import annotations

import base64
import html
import json
import secrets
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import anyio
import httpx2
import uvicorn
from anyio.abc import TaskGroup
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import AnyUrl

from mcp import Client
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

PORT = 8020
MCP_URL = "http://localhost:8010/mcp"
CLIENT_METADATA_URL = "https://appinfo/client.json"   # 앱 정보 문서 주소 = client_id
REDIRECT_URI = "http://localhost:8020/callback"        # client.json의 redirect_uris와 같아야 함
WAIT_SECONDS = 20


def log(message: str) -> None:
    print(f"[host] {message}", file=sys.stderr, flush=True)


class MemoryTokenStorage(TokenStorage):
    """토큰을 세션 메모리에만 보관. 앱을 다시 시작하면 다시 로그인해야 함."""

    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


@dataclass
class BrowserSession:
    storage: MemoryTokenStorage = field(default_factory=MemoryTokenStorage)
    auth_url: str | None = None
    auth_url_ready: anyio.Event = field(default_factory=anyio.Event)   # 인가 요청 주소가 만들어짐
    callback: AuthorizationCodeResult | Exception | None = None
    callback_ready: anyio.Event = field(default_factory=anyio.Event)   # 브라우저가 /callback 으로 돌아옴
    done: anyio.Event = field(default_factory=anyio.Event)             # 연결 성공 또는 실패
    stop: anyio.Event = field(default_factory=anyio.Event)             # 로그아웃
    client: Client | None = None
    error: str | None = None


def token_claims(token: str) -> dict:
    """화면 표시용으로 JWT 본문만 풀어 봄. 서명 확인은 MCP 서버가 하므로 여기서는 하지 않음."""
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


async def run_client(session: BrowserSession, *, task_status=anyio.TASK_STATUS_IGNORED) -> None:
    """세션 전용 작업. 여기서 Client를 열고(인가 흐름 포함), 로그아웃까지 유지한 뒤 닫음."""

    async def redirect_handler(authorization_url: str) -> None:
        log(f"① PKCE 값 만들고 ② 인가 요청 주소 준비: {authorization_url[:110]}...")
        session.auth_url = authorization_url
        session.auth_url_ready.set()

    async def callback_handler() -> AuthorizationCodeResult:
        await session.callback_ready.wait()
        if isinstance(session.callback, Exception):
            raise session.callback
        log("⑦ 콜백으로 인가 코드 받음 → ⑧ SDK가 code + code_verifier로 토큰 요청")
        return session.callback  # type: ignore[return-value]

    provider = OAuthClientProvider(
        server_url=MCP_URL,
        client_metadata=OAuthClientMetadata(
            client_name="상비약 도우미",
            redirect_uris=[AnyUrl(REDIRECT_URI)],
            grant_types=["authorization_code"],
            response_types=["code"],
            token_endpoint_auth_method="none",     # Public Client: 비밀값 없음
        ),
        storage=session.storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
        client_metadata_url=CLIENT_METADATA_URL,  # 인가 서버가 CIMD를 지원하면 이 주소를 client_id로 씀
    )
    task_status.started()
    try:
        async with httpx2.AsyncClient(auth=provider) as http, Client(
            streamable_http_client(MCP_URL, http_client=http)
        ) as client:
            session.client = client
            log("⑨ 토큰 받음, MCP 서버 연결 완료")
            session.done.set()
            await session.stop.wait()
    except Exception as exc:  # 인가 거부, 검증 실패 등. 앱 전체가 멈추지 않도록 세션에만 기록
        while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
            exc = exc.exceptions[0]   # 작업 그룹이 감싼 예외에서 실제 원인을 꺼냄
        session.error = f"{type(exc).__name__}: {exc}"
        log(f"연결 실패: {session.error}")
    finally:
        session.client = None
        session.auth_url_ready.set()
        session.done.set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with anyio.create_task_group() as tg:
        app.state.tg = tg
        app.state.sessions = {}
        yield
        for s in app.state.sessions.values():
            s.stop.set()
        tg.cancel_scope.cancel()


app = FastAPI(title="상비약 도우미", lifespan=lifespan)


def get_session(request: Request) -> BrowserSession | None:
    return app.state.sessions.get(request.cookies.get("sid", ""))


# ---------------------------------------------------------------- 화면
PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>상비약 도우미</title>
<style>
body{{font-family:Pretendard,'Malgun Gothic',sans-serif;background:#f4f6fa;margin:0;padding:40px;color:#1e2a5c}}
.card{{max-width:640px;margin:auto;background:#fff;border:1px solid #d9e0ec;border-radius:10px;padding:28px}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:#5b6475;font-size:13px;word-break:break-all}}
button{{padding:9px 18px;border:0;border-radius:6px;background:#2e74c6;color:#fff;font-size:14px;cursor:pointer}}
.ghost{{background:#e3e7ee;color:#1e2a5c}} input{{padding:8px;font-size:14px;width:220px}}
pre{{background:#eef3fa;border-radius:6px;padding:12px;white-space:pre-wrap;font-size:14px}}
.err{{color:#b3261e}} table{{font-size:13px;border-collapse:collapse}} td{{padding:2px 10px 2px 0}}
</style></head><body><div class="card"><h1>상비약 도우미</h1>
<div class="sub">CIMD Public Client 실습, client_id = {client_id}</div>{body}</div></body></html>"""


def page(body: str) -> HTMLResponse:
    return HTMLResponse(PAGE.format(client_id=html.escape(CLIENT_METADATA_URL), body=body))


@app.get("/")
async def home(request: Request, result: str = "") -> HTMLResponse:
    session = get_session(request)
    if session is None or session.client is None:
        error = f"<p class='err'>{html.escape(session.error)}</p>" if session and session.error else ""
        return page(f"""{error}
<p>로그인하면 인가 서버가 이 앱의 앱 정보 문서를 확인한 뒤 로그인과 동의 화면을 보여 줌.</p>
<form method="post" action="/login"><button>로그인</button></form>""")

    claims = token_claims(session.storage.tokens.access_token)
    rows = "".join(f"<tr><td>{k}</td><td>{html.escape(str(claims[k]))}</td></tr>"
                   for k in ("iss", "sub", "aud", "client_id", "scope") if k in claims)
    shown = f"<pre>{html.escape(result)}</pre>" if result else ""
    return page(f"""
<p><b>{html.escape(claims.get('sub', ''))}</b> 로그인됨. 받은 토큰 내용(화면 표시용):</p><table>{rows}</table>
<form method="post" action="/recommend" style="margin-top:16px">
  <input name="symptom" placeholder="증상 (두통, 감기, 소화불량, 근육통, 알레르기)">
  <button>추천 받기</button></form>{shown}
<form method="post" action="/logout" style="margin-top:16px"><button class="ghost">로그아웃</button></form>""")


@app.post("/login")
async def login(request: Request):
    old = get_session(request)
    if old is not None:
        old.stop.set()
    session = BrowserSession()
    sid = secrets.token_urlsafe(16)
    app.state.sessions[sid] = session
    await app.state.tg.start(run_client, session)   # Client 열기 시작 → 401 → SDK가 인가 흐름 시작

    with anyio.move_on_after(WAIT_SECONDS):
        await session.auth_url_ready.wait()
    target = session.auth_url or "/"
    response = RedirectResponse(target, status_code=303)   # 브라우저를 인가 서버로 보냄
    response.set_cookie("sid", sid, httponly=True, samesite="lax")
    return response


@app.get("/callback")
async def callback(request: Request):
    session = get_session(request)
    if session is None:
        return page("<p class='err'>세션이 없음. 처음부터 다시 로그인해야 함</p>")
    q = request.query_params
    if "error" in q:
        log(f"⑦ 콜백으로 오류 받음: {q['error']}")
        session.callback = RuntimeError(f"인가 서버가 거부함: {q['error']}")
    else:
        session.callback = AuthorizationCodeResult(code=q.get("code", ""), state=q.get("state"), iss=q.get("iss"))
    session.callback_ready.set()
    with anyio.move_on_after(WAIT_SECONDS):
        await session.done.wait()
    return RedirectResponse("/", status_code=303)


@app.post("/recommend")
async def recommend(request: Request, symptom: str = Form("")):
    session = get_session(request)
    if session is None or session.client is None:
        return RedirectResponse("/", status_code=303)
    result = await session.client.call_tool("recommend_otc", {"symptom": symptom})   # ⑩ 토큰을 실어 도구 호출
    text = "\n".join(c.text for c in result.content if getattr(c, "text", None))
    log(f"⑪ 도구 결과 받음: {symptom}")
    return await home(request, result=text)


@app.post("/logout")
async def logout(request: Request):
    session = app.state.sessions.pop(request.cookies.get("sid", ""), None)
    if session is not None:
        session.stop.set()
        log("로그아웃: 세션 Client 닫음")
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie("sid")
    return response


if __name__ == "__main__":
    log(f"호스트앱 시작: http://localhost:{PORT}  (client_id = {CLIENT_METADATA_URL})")
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
