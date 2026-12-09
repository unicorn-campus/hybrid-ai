"""CIMD를 지원하는 교육용 인가 서버(9000번 포트).

하는 일
  1. 메타데이터 공개: client_id_metadata_document_supported = true 로 CIMD 지원을 알림
  2. 인가 요청(/authorize): client_id(문서 주소)에서 client.json을 HTTPS로 받아 검증한 뒤
     로그인과 동의 화면을 보여 주고, 인가 코드를 콜백 주소로 보냄
  3. 토큰 요청(/token): 인가 코드와 PKCE(code_verifier)를 확인하고 RS256 JWT를 발급
  4. 공개 키(/jwks): MCP 서버가 토큰 서명을 확인할 때 씀

교육용 단순화(실제 서비스에서는 꼭 보완)
  - 사용자, 인가 코드, 서명 키를 메모리에만 둠(다시 시작하면 사라짐)
  - refresh token 없음, 앱 정보 문서 캐시 없음
  - 내부 주소 차단 같은 SSRF 방어 없음(실습 문서 주소가 컨테이너 내부 주소이기 때문)

로그의 ② ~ ⑨ 번호는 교재 「CIMD 지원 인가 서버의 사용자 인가 흐름」 장표의 번호와 같음.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx
import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jwt.algorithms import RSAAlgorithm

ISSUER = os.environ.get("ISSUER", "http://localhost:9000")  # 발급자. 브라우저와 컨테이너가 같은 주소로 부름
PORT = 9000
# appinfo(Caddy)의 로컬 인증 기관 루트 인증서. 이 파일로 앱 정보 문서의 HTTPS를 검증함
CA_FILE = os.environ.get("CIMD_CA_FILE", "/caddy-data/caddy/pki/authorities/local/root.crt")

SCOPES = {
    "otc:recommend": "증상에 맞는 상비약 추천 받기",
    "profile:read": "내 건강 정보(알레르기, 지병)를 추천에 반영",
}
REQUIRED_SCOPE = "otc:recommend"
USERS = json.loads((Path(__file__).parent / "users.json").read_text(encoding="utf-8"))  # 실습용 데모 사용자

CODE_TTL = 60      # 인가 코드 유효 시간(초)
TOKEN_TTL = 600    # access_token 유효 시간(초)
MAX_DOC_BYTES = 5 * 1024

SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # 시작할 때마다 새로 만듦
KID = "cimd-lab-key"

PENDING: dict[str, dict] = {}  # 로그인 화면을 띄운 인가 요청
CODES: dict[str, dict] = {}    # 발급한 인가 코드(한 번만 사용)

app = FastAPI(title="CIMD 실습 인가 서버")


def log(message: str) -> None:
    print(f"[auth] {message}", flush=True)


# ---------------------------------------------------------------- 메타데이터와 공개 키
@app.get("/.well-known/oauth-authorization-server")
def metadata() -> dict:
    return {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "jwks_uri": f"{ISSUER}/jwks",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": list(SCOPES),
        "client_id_metadata_document_supported": True,       # CIMD 지원 표시
        "authorization_response_iss_parameter_supported": True,  # 콜백에 iss를 붙임(RFC 9207)
    }


@app.get("/jwks")
def jwks() -> dict:
    key = RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True)
    key.update(kid=KID, use="sig", alg="RS256")
    return {"keys": [key]}


# ---------------------------------------------------------------- CIMD: 앱 정보 문서 읽기와 검증
class ClientError(Exception):
    """앱 정보 문서 문제. 콜백 주소를 믿을 수 없으므로 리디렉션하지 않고 화면에 오류를 보여 줌."""


def load_client_document(client_id: str) -> dict:
    parsed = urlparse(client_id)
    if parsed.scheme != "https" or parsed.path in ("", "/"):
        raise ClientError("client_id는 경로가 있는 HTTPS 주소여야 함")

    log(f"③ 앱 정보 문서 요청: GET {client_id}")
    try:
        response = httpx.get(client_id, verify=CA_FILE, timeout=5.0, follow_redirects=False)
    except httpx.HTTPError as exc:
        raise ClientError(f"앱 정보 문서를 가져오지 못함: {exc}") from exc
    if response.status_code != 200:
        raise ClientError(f"앱 정보 문서 응답 코드가 200이 아님: {response.status_code}")
    if len(response.content) > MAX_DOC_BYTES:
        raise ClientError("앱 정보 문서가 너무 큼")
    try:
        document = response.json()
    except ValueError as exc:
        raise ClientError("앱 정보 문서가 JSON이 아님") from exc
    log(f"④ JSON 응답: client_name={document.get('client_name')}, redirect_uris={document.get('redirect_uris')}")

    if document.get("client_id") != client_id:
        raise ClientError(f"문서의 client_id({document.get('client_id')})가 문서 주소({client_id})와 다름")
    if "client_secret" in document or "client_secret_expires_at" in document:
        raise ClientError("앱 정보 문서에는 client_secret을 둘 수 없음")
    if document.get("token_endpoint_auth_method", "none") != "none":
        raise ClientError("이 실습 인가 서버는 Public Client(token_endpoint_auth_method=none)만 받음")
    return document


# ---------------------------------------------------------------- 화면
PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>{title}</title>
<style>
body{{font-family:Pretendard,'Malgun Gothic',sans-serif;background:#f4f6fa;margin:0;padding:40px;color:#1e2a5c}}
.card{{max-width:480px;margin:auto;background:#fff;border:1px solid #d9e0ec;border-radius:10px;padding:28px}}
h1{{font-size:20px;margin:0 0 6px}} .sub{{color:#5b6475;font-size:13px;word-break:break-all}}
label{{display:block;margin:10px 0 4px;font-size:14px}} input[type=text],input[type=password]{{width:100%;padding:8px;box-sizing:border-box}}
.scope{{background:#eef3fa;border-radius:6px;padding:10px 12px;margin:6px 0;font-size:14px}}
button{{padding:9px 18px;margin:14px 8px 0 0;border:0;border-radius:6px;font-size:14px;cursor:pointer}}
.allow{{background:#2e74c6;color:#fff}} .deny{{background:#e3e7ee}} .err{{color:#b3261e;font-size:14px}}
</style></head><body><div class="card">{body}</div></body></html>"""


def error_page(message: str) -> HTMLResponse:
    body = f"<h1>인가 요청을 처리할 수 없음</h1><p class='err'>{html.escape(message)}</p>"
    return HTMLResponse(PAGE.format(title="인가 오류", body=body), status_code=400)


def login_page(rid: str, request: dict, error: str = "") -> HTMLResponse:
    scopes = ""
    for scope in request["scope"]:
        desc = html.escape(SCOPES[scope])
        if scope == REQUIRED_SCOPE:
            scopes += f"<div class='scope'>✔ {desc} <span class='sub'>({scope}, 필수)</span></div>"
        else:
            scopes += (f"<div class='scope'><label style='margin:0'><input type='checkbox' name='consent_{scope}' "
                       f"value='yes' checked> {desc} <span class='sub'>({scope})</span></label></div>")
    body = f"""
<h1>{html.escape(request['client_name'])}</h1>
<div class="sub">앱 정보 문서: {html.escape(request['client_id'])}</div>
<p style="font-size:14px">이 앱이 아래 권한을 요청함. 로그인하고 허용할 권한을 고름.</p>
<form method="post" action="/authorize">
  <input type="hidden" name="rid" value="{rid}">
  {scopes}
  <label>사용자</label><input type="text" name="username" autocomplete="off">
  <label>비밀번호</label><input type="password" name="password">
  <p class="err">{html.escape(error)}</p>
  <button class="allow" name="action" value="allow">로그인하고 허용</button>
  <button class="deny" name="action" value="deny">거부</button>
</form>"""
    return HTMLResponse(PAGE.format(title="로그인과 동의", body=body))


def redirect_with(redirect_uri: str, params: dict) -> RedirectResponse:
    params = {k: v for k, v in params.items() if v is not None}
    return RedirectResponse(f"{redirect_uri}?{urlencode(params)}", status_code=303)


# ---------------------------------------------------------------- 인가 요청
@app.get("/authorize")
def authorize(request: Request):
    q = dict(request.query_params)
    client_id = q.get("client_id", "")
    log(f"② 인가 요청 받음: client_id={client_id}")

    try:
        document = load_client_document(client_id)
        redirect_uri = q.get("redirect_uri", "")
        if redirect_uri not in document.get("redirect_uris", []):
            raise ClientError(f"redirect_uri가 앱 정보 문서의 허용 목록에 없음: {redirect_uri}")
    except ClientError as exc:
        log(f"거부: {exc}")
        return error_page(str(exc))
    log("앱 정보 검증 통과: client_id = 문서 주소, redirect_uri가 허용 목록에 있음")

    # 여기부터는 콜백 주소를 믿을 수 있으므로 오류도 콜백으로 돌려보냄
    state = q.get("state")
    if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
        return redirect_with(redirect_uri, {"error": "invalid_request", "state": state, "iss": ISSUER})
    allowed = set(document.get("scope", " ".join(SCOPES)).split())
    requested = [s for s in q.get("scope", REQUIRED_SCOPE).split() if s in SCOPES and s in allowed]
    if REQUIRED_SCOPE not in requested:
        return redirect_with(redirect_uri, {"error": "invalid_scope", "state": state, "iss": ISSUER})

    rid = secrets.token_urlsafe(16)
    PENDING[rid] = {
        "client_id": client_id,
        "client_name": document.get("client_name", client_id),
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": q["code_challenge"],
        "scope": requested,
        "resource": q.get("resource"),
        "expires": time.time() + 300,
    }
    log(f"⑤ 로그인 및 동의 화면 표시: 앱 이름={PENDING[rid]['client_name']}, 요청 범위={' '.join(requested)}")
    return login_page(rid, PENDING[rid])


@app.post("/authorize")
async def authorize_submit(request: Request):
    form = await request.form()
    rid = str(form.get("rid", ""))
    pending = PENDING.pop(rid, None)
    if pending is None or pending["expires"] < time.time():
        return error_page("인가 요청이 없거나 만료됨. 앱에서 다시 로그인을 시작해야 함")

    if form.get("action") != "allow":
        log("⑥ 사용자가 거부함 → access_denied")
        return redirect_with(pending["redirect_uri"],
                             {"error": "access_denied", "state": pending["state"], "iss": ISSUER})

    username = str(form.get("username", ""))
    password = str(form.get("password", ""))
    user = USERS.get(username)
    if user is None or not secrets.compare_digest(user["password"], password):
        log(f"로그인 실패: user={username}")
        PENDING[rid] = pending
        return login_page(rid, pending, error="사용자 또는 비밀번호가 맞지 않음")

    granted = [s for s in pending["scope"] if s == REQUIRED_SCOPE or form.get(f"consent_{s}") == "yes"]
    log(f"⑥ 로그인과 동의 제출: user={username}, 허용 범위={' '.join(granted)}")

    code = secrets.token_urlsafe(32)
    CODES[code] = {**pending, "sub": username, "scope": granted, "expires": time.time() + CODE_TTL}
    log(f"⑦ 인가 코드 발급, 콜백으로 보냄: {pending['redirect_uri']}")
    return redirect_with(pending["redirect_uri"], {"code": code, "state": pending["state"], "iss": ISSUER})


# ---------------------------------------------------------------- 토큰 요청
def token_error(error: str, description: str) -> JSONResponse:
    log(f"토큰 거부: {error} ({description})")
    return JSONResponse({"error": error, "error_description": description}, status_code=400)


@app.post("/token")
async def token(request: Request):
    form = await request.form()
    client_id = str(form.get("client_id", ""))
    log(f"⑧ 토큰 요청 받음: client_id={client_id}")
    if form.get("grant_type") != "authorization_code":
        return token_error("unsupported_grant_type", "authorization_code만 지원")

    issued = CODES.pop(str(form.get("code", "")), None)  # 한 번 쓰면 지움
    if issued is None or issued["expires"] < time.time():
        return token_error("invalid_grant", "인가 코드가 없거나 만료됨")
    if issued["client_id"] != client_id or issued["redirect_uri"] != form.get("redirect_uri"):
        return token_error("invalid_grant", "client_id 또는 redirect_uri가 인가 요청 때와 다름")

    verifier = str(form.get("code_verifier", ""))
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    if not secrets.compare_digest(challenge, issued["code_challenge"]):
        return token_error("invalid_grant", "PKCE 확인 실패: SHA-256(code_verifier)가 code_challenge와 다름")
    log("PKCE 확인 통과: SHA-256(code_verifier) = 인가 요청 때 받은 code_challenge")

    resource = form.get("resource") or issued["resource"]
    if issued["resource"] and resource != issued["resource"]:
        return token_error("invalid_target", "resource가 인가 요청 때와 다름")

    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "sub": issued["sub"],
        "aud": resource,               # 이 토큰을 쓸 MCP 서버 주소
        "client_id": client_id,
        "scope": " ".join(issued["scope"]),
        "iat": now,
        "exp": now + TOKEN_TTL,
        "jti": secrets.token_hex(8),
    }
    access_token = jwt.encode(claims, SIGNING_KEY, algorithm="RS256", headers={"kid": KID})
    log(f"⑨ access_token 발급: sub={claims['sub']}, aud={claims['aud']}, scope={claims['scope']}, "
        f"유효 {TOKEN_TTL}초")
    return JSONResponse(
        {"access_token": access_token, "token_type": "Bearer", "expires_in": TOKEN_TTL, "scope": claims["scope"]},
        headers={"Cache-Control": "no-store"},
    )


if __name__ == "__main__":
    log(f"인가 서버 시작: {ISSUER}  (앱 정보 문서 HTTPS 검증용 루트 인증서: {CA_FILE})")
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
