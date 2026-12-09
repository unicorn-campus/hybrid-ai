# 실습 8. CIMD 인가 실습(Public Client)

client_id를 미리 등록하지 않은 앱이 **앱 정보 문서 주소(URL)를 client_id로 보내** 인가를 받는 흐름을 실행함.  
호스트앱, 인가 서버, MCP 서버, 앱 정보 문서 웹서버를 모두 PC의 컨테이너로 띄우므로 별도 서버가 필요 없음.

- **예제**: 증상에 맞는 상비약 추천. 로그인한 사용자의 건강 정보(알레르기, 지병)를 반영함
- **확인할 것**: 교재 「CIMD 지원 인가 서버의 사용자 인가 흐름」 장표의 ① ~ ⑪ 단계가 실제 로그에 그대로 나옴

## 구조

```text
PC 브라우저
  │ http://localhost:8020  호스트앱 화면
  │ http://localhost:9000  로그인과 동의 화면
  ▼
┌─ 네트워크 공간 하나(pc 컨테이너) ─────────────────────┐
│  host  호스트앱(8020)    Public Client, MCP 클라이언트  │
│  auth  인가 서버(9000)   CIMD 지원                     │
│  mcp   MCP 서버(8010)    상비약 추천 도구               │
└──────────────────────┬─────────────────────────────────┘
                       │ https://appinfo/client.json (인가 서버만 읽음)
                       ▼
              appinfo  앱 정보 문서 웹서버(Caddy, HTTPS)
```

| 파일 | 역할 |
|---|---|
| `compose.yaml` | 컨테이너 5개 구성. `auth`, `mcp`, `host`는 `pc`의 네트워크 공간을 함께 씀 |
| `appinfo/site/client.json` | 앱 정보 문서. `client_id`는 이 문서 자신의 주소 |
| `appinfo/Caddyfile` | 앱 정보 문서를 HTTPS로 게시. `tls internal`로 Caddy가 만든 로컬 인증 기관의 인증서 사용 |
| `auth/auth_server.py` | 인가 서버. 문서 가져오기와 검증, 로그인과 동의 화면, PKCE 확인, JWT 발급 |
| `auth/users.json` | 실습용 데모 사용자 2명과 비밀번호(비밀번호 = 사용자 ID) |
| `mcp_server/otc_server.py` | MCP 서버. JWT 확인 후 도구 `recommend_otc(symptom)` 제공 |
| `mcp_server/otc_data.json` | 상비약, 증상별 후보, 사용자별 건강 정보(학습용 예시 데이터) |
| `host/host_app.py` | 호스트앱. SDK `OAuthClientProvider`에 `client_metadata_url`을 주어 CIMD로 인가 받음 |
| `PLAN.md` | 구현 전 검토와 계획서 |

## 왜 이렇게 구성했나

| 문제 | 해결 |
|---|---|
| CIMD 명세와 SDK 모두 앱 정보 문서 주소로 HTTPS를 요구함 | Caddy의 `tls internal`로 HTTPS 게시. 문서를 읽는 쪽은 인가 서버뿐이라 인가 서버만 Caddy 루트 인증서를 믿게 함 |
| 컨테이너 안의 `localhost`는 그 컨테이너 자신이라, 브라우저와 컨테이너가 보는 주소가 어긋남 | `auth`, `mcp`, `host`가 네트워크 공간 하나를 함께 씀(`network_mode: service:pc`). PC에 앱 세 개를 설치한 것처럼 셋 다 `localhost`로 서로를 부름 |
| 인가 서버 발급자(iss)가 HTTP임 | OAuth와 SDK 모두 루프백(`localhost`)의 HTTP는 예외로 허용함. 실제 서비스는 HTTPS 필수 |

호스트앱은 사용자 PC에서 돌아가는 앱이라 비밀값을 안전하게 보관할 수 없어 Public Client로 둠.  
서버에 배포하는 앱이라면 Confidential Client가 맞고, CIMD에서는 문서에 공개 키(`jwks`)를 두고 `private_key_jwt`로 인증함.

## 실행 방법

준비: Docker Desktop을 켬. 실습 6(캐시 힌트)이 8010, 8020번 포트를 쓰고 있으면 먼저 끔.

```powershell
cd cimd_auth
docker compose up -d --build
```

처음에는 이미지 빌드로 1 ~ 2분 걸림. 아래 명령으로 다섯 개가 모두 `running`인지 확인함.

```powershell
docker compose ps
```

### 데모 사용자

| 사용자 ID | 비밀번호 | 등록된 건강 정보 | 「두통」 추천에서 빠지는 약 |
|---|---|---|---|
| `user-a` | `user-a` | 아세트아미노펜 알레르기 | 타이레놀정 |
| `user-b` | `user-b` | 위장 질환(소염진통제 피함) | 애드빌정, 탁센 |

비밀번호는 실습 편의상 사용자 ID와 같게 둠. 실제 값은 `auth/users.json`에서 확인함.

```powershell
Get-Content auth/users.json
```

macOS와 Linux는 `cat auth/users.json`을 씀.  
사용자를 추가하거나 비밀번호를 바꾸려면 이 파일을 고친 뒤 `docker compose restart auth`를 실행함.  
건강 정보는 `mcp_server/otc_data.json`의 `profiles`에 있음.

### 진행 순서

브라우저에서 `http://localhost:8020`을 열고 진행함.

1. **로그인** 버튼을 누름 → 인가 서버의 로그인과 동의 화면으로 이동
2. 화면 맨 위의 앱 이름 「상비약 도우미」는 인가 서버가 앱 정보 문서에서 읽어 온 값임
3. 사용자 `user-a`, 비밀번호 `user-a`를 넣고 **로그인하고 허용**을 누름
4. 호스트앱 화면에 받은 토큰 내용(iss, sub, aud, client_id, scope)이 보임
5. 증상에 `두통`을 넣고 **추천 받기**를 누름

단계별 로그는 다른 터미널에서 봄.

```powershell
docker compose logs -f auth mcp host
```

끌 때는 아래 명령을 씀. `-v`는 Caddy 인증서 보관 볼륨까지 지움.

```powershell
docker compose down -v
```

## 실행 결과

### 화면

`user-a`(아세트아미노펜 알레르기)로 로그인해 `두통`을 넣은 결과

```text
[두통] 상비약 추천 (사용자: user-a)
건강 정보 반영: 아세트아미노펜 알레르기
- 애드빌정: 진통, 소염 (성분: 이부프로펜) / 주의: 공복 복용을 피함. 위장 질환이 있으면 상담
- 탁센: 진통, 소염 (성분: 나프록센) / 주의: 위장 질환이 있으면 상담
제외: 타이레놀정(아세트아미노펜)
※ 학습용 예시 데이터. 실제 복용 전 약사와 상담
```

### 로그(컨테이너별로 모아 정리)

```text
[host] ① PKCE 값 만들고 ② 인가 요청 주소 준비: http://localhost:9000/authorize?...client_id=https%3A%2F%2Fappinfo%2Fclient.json...
[auth] ② 인가 요청 받음: client_id=https://appinfo/client.json
[auth] ③ 앱 정보 문서 요청: GET https://appinfo/client.json
[auth] ④ JSON 응답: client_name=상비약 도우미, redirect_uris=['http://localhost:8020/callback']
[auth] 앱 정보 검증 통과: client_id = 문서 주소, redirect_uri가 허용 목록에 있음
[auth] ⑤ 로그인 및 동의 화면 표시: 앱 이름=상비약 도우미, 요청 범위=otc:recommend profile:read
[auth] ⑥ 로그인과 동의 제출: user=user-a, 허용 범위=otc:recommend profile:read
[auth] ⑦ 인가 코드 발급, 콜백으로 보냄: http://localhost:8020/callback
[host] ⑦ 콜백으로 인가 코드 받음 → ⑧ SDK가 code + code_verifier로 토큰 요청
[auth] ⑧ 토큰 요청 받음: client_id=https://appinfo/client.json
[auth] PKCE 확인 통과: SHA-256(code_verifier) = 인가 요청 때 받은 code_challenge
[auth] ⑨ access_token 발급: sub=user-a, aud=http://localhost:8010/mcp, scope=otc:recommend profile:read, 유효 600초
[host] ⑨ 토큰 받음, MCP 서버 연결 완료
[mcp] ⑩ 토큰 확인 통과: 서명, iss=http://localhost:9000, aud=http://localhost:8010/mcp, sub=user-a, scope=otc:recommend profile:read
[mcp] 추천: user=user-a, 증상=두통, 건강 정보 반영, 제외=['타이레놀정(아세트아미노펜)']
[host] ⑪ 도구 결과 받음: 두통
```

`docker compose logs`는 컨테이너마다 따로 모아 보여 주므로 실제 화면에서는 순서가 섞여 보일 수 있음.  
`[mcp] ⑩` 줄은 MCP 요청(연결, 도구 목록, 도구 호출)마다 한 번씩 나옴.

확인할 점

1. 호스트앱에는 `client_secret`도, 미리 등록한 client_id도 없음. client_id 자리에 문서 주소가 감
2. 인가 서버는 ②를 받은 뒤 ③ ④로 문서를 직접 가져와 `client_id`와 `redirect_uri`를 확인함
3. 비밀값 대신 PKCE가 인가 코드를 지킴. ⑧에서 `code_verifier`가 맞아야 토큰이 나옴
4. MCP 서버는 인가 서버의 공개 키로 서명을 확인하고 `iss`, `aud`, `scope`, `sub`를 봄

## 실패 확인

| 확인 | 방법 | 결과(실제 실행) |
|---|---|---|
| 허용 목록에 없는 콜백 주소 | 아래 1번 명령 | 400. `redirect_uri가 앱 정보 문서의 허용 목록에 없음` |
| 문서의 client_id가 문서 주소와 다름 | 아래 2번 명령(`client-mismatch.json`) | 400. `문서의 client_id(...)가 문서 주소(...)와 다름` |
| 앱 정보 문서가 없음 | 2번 명령의 주소를 `none.json`으로 바꿈 | 400. `앱 정보 문서 응답 코드가 200이 아님: 404` |
| 토큰 없이 MCP 호출 | 아래 3번 명령 | 401과 `WWW-Authenticate`의 `resource_metadata` 안내 |
| `profile:read` 거부 | 동의 화면에서 건강 정보 항목을 끄고 `user-b`로 로그인 | 토큰 scope가 `otc:recommend`만. 「건강 정보 미반영」 일반 추천 3개 |
| 동의 거부 | 동의 화면에서 **거부** | 호스트앱에 `인가 서버가 거부함: access_denied` |

콜백 주소와 문서 문제는 인가 서버가 콜백으로 돌려보내지 않고 자기 화면에 오류를 보여 줌.  
콜백 주소를 믿을 수 없는 상태에서 리디렉션하면 공격자 주소로 코드를 보낼 수 있기 때문임.

```powershell
# 1. 허용 목록에 없는 콜백 주소
curl.exe -s "http://localhost:9000/authorize?response_type=code&client_id=https%3A%2F%2Fappinfo%2Fclient.json&redirect_uri=http%3A%2F%2Flocalhost%3A8020%2Fevil&state=x&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM&code_challenge_method=S256"
```

```powershell
# 2. 문서의 client_id가 문서 주소와 다름
curl.exe -s "http://localhost:9000/authorize?response_type=code&client_id=https%3A%2F%2Fappinfo%2Fclient-mismatch.json&redirect_uri=http%3A%2F%2Flocalhost%3A8020%2Fcallback&state=x&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM&code_challenge_method=S256"
```

```powershell
# 3. 토큰 없이 MCP 호출
curl.exe -s -i -X POST http://localhost:8010/mcp
```

## 교육용 단순화

실제 서비스로 옮길 때 보완할 점

- 인가 서버: 사용자, 인가 코드, 서명 키를 메모리에만 둠. 다시 시작하면 모두 사라지고 받은 토큰도 무효가 됨
- refresh token 없음. 토큰 유효 시간(600초)이 지나면 다시 로그인
- 앱 정보 문서 캐시 없음. 인가 요청마다 문서를 새로 가져옴
- SSRF 방어 없음. 실제 인가 서버는 client_id 주소가 내부망 주소인지 확인하고 막아야 함(이 실습은 문서가 내부 주소라 생략)
- 직접 만든 인가 서버는 흐름을 보이기 위한 것임. 실제 서비스는 검증된 제품(Keycloak 등)을 씀

## 문제가 생겼을 때

| 증상 | 확인할 내용 |
|---|---|
| `docker compose`가 엔진에 접속하지 못함 | Docker Desktop이 켜져 있는지 확인 |
| 8010, 8020, 9000번 포트가 이미 쓰임 | 실습 6 서버나 다른 프로그램을 끔 |
| 로그인 버튼을 눌러도 화면이 그대로임 | `docker compose logs host`에서 오류 확인. 인가 서버(`auth`)가 켜져 있는지 확인 |
| 인가 서버가 앱 정보 문서를 못 가져옴 | `docker compose logs appinfo`에서 인증서 발급 줄 확인. `docker compose restart auth` |
| 컨테이너를 다시 띄운 뒤 화면 오류 | 인가 서버 서명 키가 바뀌어 예전 토큰이 무효임. 로그아웃 후 다시 로그인 |
