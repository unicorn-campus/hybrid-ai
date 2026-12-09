"""상비약 추천 MCP 서버(8010번 포트). 인가 서버가 발급한 JWT로만 부를 수 있음.

토큰 확인(⑩)
  1. 서명: 인가 서버의 공개 키(/jwks)로 RS256 서명을 확인
  2. iss : 우리가 믿는 인가 서버(http://localhost:9000)가 발급했는지
  3. aud : 이 MCP 서버(http://localhost:8010/mcp)용으로 발급했는지
  4. exp : 만료되지 않았는지
  5. scope: 도구 안에서 otc:recommend(필수), profile:read(건강 정보 반영)를 확인

권한 범위를 미들웨어 필수값(required_scopes)으로 두지 않은 까닭
  SDK는 보호 리소스 메타데이터의 scopes_supported를 required_scopes로 채우고, 클라이언트는 그 목록을
  그대로 요청함. 필수값에 profile:read를 넣으면 사용자가 그 권한을 거부했을 때 403이 되어 버림.
  그래서 필수값은 비워 두고, 클라이언트가 인가 서버 메타데이터의 scopes_supported(두 범위 모두)를
  요청하게 한 뒤, 범위 확인은 도구 안에서 함.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import anyio
import jwt
from jwt import PyJWKClient

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

ISSUER = os.environ.get("ISSUER", "http://localhost:9000")
PORT = 8010
MCP_PATH = "/mcp"
RESOURCE_URL = f"http://localhost:{PORT}{MCP_PATH}"   # 토큰의 aud와 같아야 함

DATA = json.loads((Path(__file__).parent / "otc_data.json").read_text(encoding="utf-8"))
DRUGS: dict[str, dict] = DATA["drugs"]          # 상비약 정보
SYMPTOMS: dict[str, list[str]] = DATA["symptoms"]  # 증상 → 후보 약
PROFILES: dict[str, dict] = DATA["profiles"]    # 사용자(sub) → 건강 정보

jwks_client = PyJWKClient(f"{ISSUER}/jwks", cache_keys=True)


def log(message: str) -> None:
    print(f"[mcp] {message}", file=sys.stderr, flush=True)


class JwtTokenVerifier:
    """요청마다 Authorization 헤더의 토큰을 확인. None을 돌려주면 SDK가 401로 거절함."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            # PyJWKClient는 동기 함수라 별도 스레드에서 공개 키를 가져옴
            key = await anyio.to_thread.run_sync(jwks_client.get_signing_key_from_jwt, token)
            claims = jwt.decode(token, key.key, algorithms=["RS256"], issuer=ISSUER, audience=RESOURCE_URL,
                                options={"require": ["exp", "iss", "aud", "sub"]})
        except jwt.PyJWTError as exc:
            log(f"⑩ 토큰 거부: {type(exc).__name__}: {exc}")
            return None
        scopes = claims.get("scope", "").split()
        log(f"⑩ 토큰 확인 통과: 서명, iss={claims['iss']}, aud={claims['aud']}, sub={claims['sub']}, "
            f"scope={' '.join(scopes)}")
        return AccessToken(token=token, client_id=claims.get("client_id", ""), scopes=scopes,
                           expires_at=claims["exp"], resource=claims["aud"], subject=claims["sub"],
                           claims={"iss": claims["iss"]})


mcp = MCPServer(
    "OtcAdvisor",
    instructions="증상에 맞는 상비약을 추천하는 학습용 서버. 사용자가 허용하면 건강 정보를 반영함",
    token_verifier=JwtTokenVerifier(),
    auth=AuthSettings(
        issuer_url=ISSUER,                 # 보호 리소스 메타데이터에 "이 인가 서버를 쓰라"고 알림
        resource_server_url=RESOURCE_URL,
        validate_token_resource=True,      # aud가 이 서버가 아닌 토큰은 거절
    ),
)


@mcp.tool()
def recommend_otc(symptom: str) -> str:
    """증상(예: 두통, 감기, 소화불량, 근육통, 알레르기)에 맞는 상비약을 추천함."""
    token = get_access_token()
    scopes = set(token.scopes) if token else set()
    user = token.subject if token else None
    if "otc:recommend" not in scopes:
        return "권한 없음: otc:recommend 범위가 있는 토큰이 필요함"

    candidates = SYMPTOMS.get(symptom.strip())
    if candidates is None:
        return f"'{symptom}'에 맞는 상비약 정보 없음. 가능한 증상: {', '.join(SYMPTOMS)}"

    lines = [f"[{symptom}] 상비약 추천 (사용자: {user})"]
    excluded = []
    if "profile:read" in scopes and user in PROFILES:
        profile = PROFILES[user]
        avoid = set(profile["avoid_ingredients"])
        lines.append(f"건강 정보 반영: {profile['note']}")
        kept = []
        for name in candidates:
            hit = avoid & set(DRUGS[name]["ingredients"])
            (excluded.append(f"{name}({', '.join(sorted(hit))})") if hit else kept.append(name))
        candidates = kept
        log(f"추천: user={user}, 증상={symptom}, 건강 정보 반영, 제외={excluded}")
    else:
        lines.append("건강 정보 미반영: profile:read 권한이 없어 일반 추천만 함")
        log(f"추천: user={user}, 증상={symptom}, 건강 정보 미반영")

    for name in candidates:
        drug = DRUGS[name]
        lines.append(f"- {name}: {drug['effect']} (성분: {', '.join(drug['ingredients'])}) / 주의: {drug['caution']}")
    if excluded:
        lines.append(f"제외: {', '.join(excluded)}")
    if not candidates:
        lines.append("- 맞는 상비약 없음. 약사와 상담 필요")
    lines.append("※ 학습용 예시 데이터. 실제 복용 전 약사와 상담")
    return "\n".join(lines)


if __name__ == "__main__":
    log(f"MCP 서버 시작: {RESOURCE_URL}  (믿는 인가 서버: {ISSUER})")
    # 컨테이너 밖(포트 공개)에서도 들어오도록 0.0.0.0에서 기다림
    mcp.run(transport="streamable-http", host="0.0.0.0", port=PORT, streamable_http_path=MCP_PATH)
