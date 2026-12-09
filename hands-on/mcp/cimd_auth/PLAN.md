# CIMD를 쓰는 Public Client 인가 실습 계획서

## 1. 목표

- PC 한 대에서 컨테이너 4개(호스트앱, 인가 서버, MCP 서버, 앱 정보 문서 웹서버)로 CIMD 인가 흐름을 끝까지 실행
- 교재 「CIMD 지원 인가 서버의 사용자 인가 흐름」 장표의 ① ~ ⑪ 단계를 실제 로그로 하나씩 확인
- 예제 주제: 증상에 맞는 상비약 추천

## 2. 검토 결과: 구현 가능

| 검토 항목 | 결과 | 근거 |
|---|---|---|
| 클라이언트의 CIMD 지원 | 가능 | 실습 가상환경의 MCP SDK 2.3.0 `OAuthClientProvider(client_metadata_url=...)`. 인가 서버가 `client_id_metadata_document_supported`를 알리면 문서 주소를 client_id로 씀 |
| MCP 서버의 토큰 검증 | 가능 | SDK의 `TokenVerifier`, `AuthSettings`(보호 리소스 메타데이터 제공). 캐시 힌트 실습에서 같은 구조를 이미 실행함 |
| 컨테이너용 인가 서버 | 가능(직접 구현 권장) | 아래 3절 |
| PC의 Docker | 설치됨, 실행 필요 | Docker 27.5.1, Compose 2.32.4. 검토 시점에 Docker Desktop 엔진이 꺼져 있었음 |

### 2.1 걸림돌과 해결

| 걸림돌 | 내용 | 해결 |
|---|---|---|
| 앱 정보 문서의 HTTPS | SDK는 `client_metadata_url`이 HTTPS가 아니면 거부함. CIMD 명세도 HTTPS 주소를 요구함 | 앱 정보 문서 웹서버를 Caddy로 띄우고 `tls internal`(자체 로컬 인증 기관)로 HTTPS 제공. 문서를 읽는 쪽은 인가 서버뿐이라, 인가 서버 컨테이너만 Caddy의 루트 인증서를 신뢰하면 됨. 브라우저 경고 없음 |
| 주소 불일치 | 브라우저는 `localhost`로 인가 서버에 가지만, 컨테이너 안에서 `localhost`는 자기 자신임. 발급자(iss) 주소가 어긋나면 토큰 검증이 실패함 | 인가 서버, MCP 서버, 호스트앱이 네트워크 공간 하나를 함께 씀(`network_mode: service:pc`). PC에 앱 3개를 설치한 것처럼 셋 다 `localhost`로 서로를 부름 |
| 인가 서버의 HTTP | OAuth는 인가 서버에 HTTPS를 요구하지만 루프백(localhost)은 예외로 허용함 | 인가 서버 발급자는 `http://localhost:9000`. SDK도 localhost의 HTTP는 허용함 |
| 콜백 주소 | 인가 코드는 브라우저를 거쳐 호스트앱으로 돌아와야 함 | `http://localhost:8020/callback`. client.json의 `redirect_uris`에 같은 값을 적음 |

## 3. 인가 서버 선택

| 후보 | 장점 | 단점 | 판단 |
|---|---|---|---|
| **직접 구현(Python, 약 200줄)** | CIMD 단계(문서 가져오기, client_id 대조, redirect_uri 확인)가 코드와 로그에 그대로 보임. 이미지가 작고 바로 시작됨 | 실제 제품이 아님. 교육용 단순화를 명시해야 함 | **권장** |
| Keycloak 26.6 이상 | 실제 제품. MCP 연동 문서 있음 | CIMD가 실험 기능(`--features=cimd`)이라 바뀔 수 있음. 클라이언트 정책 설정이 필요함. 이미지가 크고 시작이 느림. 26.7 기준 Resource Indicators(`resource` 값) 미지원이라 SDK가 보내는 `resource`와 토큰 대상 검증을 따로 맞춰야 함 | 실제 제품 체험용 추가 실습으로 미룸 |

직접 구현하는 인가 서버의 범위

- 메타데이터: `/.well-known/oauth-authorization-server`(`client_id_metadata_document_supported: true`)
- 인가 요청: `/authorize`. client_id 주소에서 client.json을 HTTPS로 받아 검증한 뒤 로그인과 동의 화면 표시.  
  동의 화면에는 문서에서 읽은 앱 이름(`client_name`)을 보여 줌
- 토큰: `/token`. 인가 코드와 PKCE(`code_verifier`) 확인 후 RS256 JWT 발급(`iss`, `sub`, `aud`, `scope`, `exp`)
- 공개 키: `/jwks`. MCP 서버가 서명을 확인할 때 씀
- 데모 사용자 2명(비밀번호는 실습용 고정값, 설정 파일에 둠)
- 하지 않는 것: refresh token, 문서 캐시 정책, SSRF 방어 전부(내부 주소 차단 등은 설명으로만 다룸)

## 4. 구성

```text
PC(브라우저)
  │ http://localhost:8020  호스트앱 화면
  │ http://localhost:9000  로그인과 동의 화면
  ▼
┌─ 네트워크 공간 하나(pc) ───────────────────────────┐
│  host  호스트앱(FastAPI, 8020)   Public Client       │
│  auth  인가 서버(FastAPI, 9000)  CIMD 지원           │
│  mcp   MCP 서버(8010)            상비약 추천 도구     │
└──────────────────────┬─────────────────────────────┘
                       │ https://appinfo/client.json (인가 서버만 읽음)
                       ▼
              appinfo  앱 정보 문서 웹서버(Caddy, HTTPS)
```

| 컨테이너 | 역할 | 주요 파일 |
|---|---|---|
| `pc` | 네트워크 공간만 제공. 포트 8020, 9000을 PC에 공개 | 이미지만 사용(작은 대기용 이미지) |
| `appinfo` | client.json을 HTTPS로 게시 | `appinfo/Caddyfile`, `appinfo/client.json` |
| `auth` | 인가 서버 | `auth/auth_server.py`, `auth/Dockerfile` |
| `mcp` | MCP 서버, 토큰 검증 | `mcp/otc_server.py`, `mcp/Dockerfile` |
| `host` | 호스트앱 화면, MCP 클라이언트(Public Client) | `host/host_app.py`, `host/Dockerfile` |

- 실행은 `docker compose up --build` 한 번. 별도 서버나 클라우드 없음
- 폴더: `hands-on/mcp/cimd_auth/`

## 5. 예제: 증상에 맞는 상비약 추천

- 도구 `recommend_otc(symptom)`: 증상(두통, 감기, 소화불량 등)에 맞는 상비약 후보와 복용 주의 반환
- 데이터: 상비약 10종 안팎의 작은 JSON(이름, 성분, 효능, 주의)
- 결과 끝에 「약사와 상담 후 복용」 안내 고정

### 추천: 사용자 정보를 반영하는 추천으로 확장

상비약 추천만으로는 「누가 로그인했는지」가 결과에 영향을 주지 않아, 사용자 로그인 인가를 쓰는 이유가 약하게 보임.  
사용자별 건강 정보를 MCP 서버에 두면 인가의 의미가 분명해짐.

| 사용자 | 등록된 정보 | 「두통」 추천 결과 |
|---|---|---|
| user-a | 아세트아미노펜 알레르기 | 이부프로펜 계열만 추천 |
| user-b | 위장 질환 | 아세트아미노펜 계열만 추천(소염진통제 제외) |

- 도구가 토큰의 `sub`(사용자)로 건강 정보를 찾아 후보를 거름
- 권한 범위 2개: `otc:recommend`(추천), `profile:read`(건강 정보 반영). 동의 화면에서 둘 다 보여 줌
- 대안 예제(사내 문서 검색 등)보다 기존 실습(캐시 힌트 장바구니, 상비약 온톨로지)과 주제가 이어져 이 확장을 권장함

## 6. 흐름과 확인 방법

| 장표 단계 | 실습에서 확인하는 곳 |
|---|---|
| ① PKCE 값 생성, 브라우저 열기 | 호스트앱 로그(code_challenge), 화면의 로그인 버튼 |
| ② 인가 요청 + client_id(문서 URL) | 인가 서버 로그의 `client_id=https://appinfo/client.json` |
| ③ ④ client.json 요청과 응답 | 인가 서버 로그, appinfo 접근 로그 |
| 앱 정보 검증 | 인가 서버 로그(client_id 일치, redirect_uri 허용 목록) |
| ⑤ ⑥ 로그인과 동의 | 브라우저 화면(문서에서 읽은 앱 이름 표시) |
| ⑦ ⑧ ⑨ 인가 코드, 토큰 교환 | 호스트앱 로그(code_verifier), 인가 서버 로그(PKCE 일치) |
| ⑩ 도구 호출, 토큰 검증, ⑪ 결과 | MCP 서버 로그(iss, aud, scope, sub), 화면의 추천 결과 |

실패 확인(각각 한 번씩)

- client.json의 `redirect_uris`에 없는 콜백 주소로 요청하면 인가 서버가 거부
- client.json의 `client_id`가 문서 주소와 다르면 거부
- 토큰 없이 MCP 서버를 부르면 401과 보호 리소스 메타데이터 안내
- `profile:read`에 동의하지 않으면 건강 정보를 반영하지 않은 일반 추천만 반환

## 7. 작업 순서

| 단계 | 내용 | 완료 기준 |
|---|---|---|
| 1 | appinfo(Caddy, client.json)와 auth 작성 | auth 컨테이너에서 `https://appinfo/client.json`을 인증서 오류 없이 읽음 |
| 2 | mcp 서버 작성 | 토큰 없이 부르면 401, 올바른 토큰이면 추천 결과 |
| 3 | host 앱 작성(SDK `OAuthClientProvider`, 화면 1장) | 로그인부터 추천 결과까지 브라우저에서 한 바퀴 |
| 4 | 실패 확인 4가지 | 각각 기대한 거부 또는 일반 추천 |
| 5 | README 작성(실습 8), 실행 결과 기록 | 처음 보는 사람이 README만으로 실행 가능 |

- 검증은 실제 컨테이너 실행과 브라우저 동작(이 PC의 브라우저 창)으로 함. 실행하지 않은 단계는 완료로 보고하지 않음
- 교재 장표 추가는 실습 완료 뒤 따로 정함

## 8. 결정과 결과

- 2026-12-10 결정: 인가 서버 직접 구현, 사용자 건강 정보 반영, 화면 한 장(LLM 없음)
- 2026-12-10 실행: 정상 흐름(① ~ ⑪)과 실패 확인 6가지를 컨테이너와 브라우저로 확인함. 결과는 [README.md](README.md)
