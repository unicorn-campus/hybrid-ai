# 실습 6. 캐시 힌트(ttlMs, cacheScope)

프론트엔드의 요청을 받는 백엔드가 호스트앱이고, 이 호스트앱이 MCP 서버를 쓰는 구조에서 캐시 힌트가 어떻게 동작하는지 확인함.  
핵심은 두 가지임.

- **MCP 서버**: `cache_hints`로 메서드별 유효 시간과 공유 범위만 정함
- **호스트앱**: 캐시 코드는 없음. 로그인한 사용자마다 MCP `Client`를 하나 만들어 **세션 동안 살려 두고**, 세션이 끝나면 닫음

## 구조

```text
[프론트엔드 흉내] frontend_sim.py
   사용자 A, 사용자 B
        │  HTTP 요청 + X-Session-Id 헤더
        ▼
[호스트앱 백엔드] host_app.py (FastAPI, 8020번 포트)
   세션 A → Client A (캐시 A)
   세션 B → Client B (캐시 B)
        │  MCP 요청 + 사용자 토큰(Authorization: Bearer)
        ▼
[MCP 서버] drug_server.py (8010번 포트)
   cache_hints  tools/list: 60초, public
                resources/read: 5초, private
```

| 파일 | 역할 |
|---|---|
| `server/drug_server.py` | MCP 서버. 도구 `search_drug`, 리소스 `cart://me`(사용자별 장바구니), 처리 횟수 확인 주소 `/stats` |
| `host/host_app.py` | 호스트앱 백엔드. 로그인 때 사용자 토큰을 실은 `Client`를 열고, 로그아웃이나 만료 때 닫음 |
| `frontend/frontend_sim.py` | 브라우저 대신 호스트앱에 요청을 보내고, 단계마다 MCP 서버가 실제로 일한 횟수를 보여 줌 |

## 서버가 하는 일: cache_hints 한 표

```python
mcp = DrugServer(
    "DrugServer",
    cache_hints={
        "tools/list": CacheHint(ttl_ms=60_000, scope="public"),     # 누구에게나 같음, 60초
        "resources/read": CacheHint(ttl_ms=5_000, scope="private"),  # 사용자마다 다름, 5초
    },
    ...
)
```

도구 함수와 리소스 함수 안에는 캐시 코드가 없음. 장바구니 유효 시간 5초는 실습에서 만료를 빨리 보려고 짧게 둔 값임.

## 호스트앱이 하는 일: 세션마다 Client 하나

```python
# 로그인할 때: 그 사용자의 토큰으로 Client를 열어 둠(cache 설정은 기본값)
session_id = await app.state.pool.open(user, token)

# 요청이 올 때: 세션의 Client를 빌려 씀. 캐시 관련 코드는 없음
client = app.state.pool.get(session_id).client
result = await client.list_tools()

# 로그아웃할 때: Client를 닫음(캐시도 함께 사라짐)
app.state.pool.close(session_id)
```

요청마다 `async with Client(...)`로 새로 만들고 닫으면 캐시가 Client와 함께 매번 사라짐.  
그래서 비교용 주소(`/api/naive/...`)는 같은 요청을 몇 번 보내도 늘 MCP 서버까지 감.

### Client를 전용 작업에서 여는 이유

`Client`는 연 작업(task)에서 닫아야 함(anyio 규칙).  
로그인 요청에서 열고 로그아웃 요청에서 닫으면 서로 다른 작업이라 오류가 남.  
그래서 `SessionPool`은 세션마다 전용 작업을 하나 띄워 그 안에서 Client를 열고, 닫으라는 신호(`stop`)가 올 때까지 기다렸다가 같은 작업 안에서 닫음.  
요청 처리 함수는 열려 있는 Client를 빌려 쓰기만 함.

### 세션 정리

로그아웃하지 않고 떠난 사용자의 Client가 쌓이지 않도록 `reap_idle`이 10초마다 확인해, 300초 동안 요청이 없는 세션을 닫음.

## 실행 방법

터미널 3개를 쓰며, **세 터미널 모두 `hands-on/mcp` 폴더에서 가상환경을 켠 상태**여야 함.  
처음 한 번은 라이브러리를 설치함.

```powershell
python -m pip install -r cache_hints/requirements.txt
```

```powershell
# 터미널 A: MCP 서버
python cache_hints/server/drug_server.py
```

```powershell
# 터미널 B: 호스트앱 백엔드
python cache_hints/host/host_app.py
```

```powershell
# 터미널 C: 프론트엔드 흉내(10초쯤 걸림)
python cache_hints/frontend/frontend_sim.py
```

## 실행 결과

터미널 C(프론트엔드 흉내)

```text
로그인 완료: user-a, user-b (열린 세션 2개)

① A 도구 목록  →  MCP 서버 +1  [tools/list user-a 1번]
      응답: {'tools': ['search_drug']}
② A 도구 목록 2번 더  →  MCP 서버 +0  [서버에 안 감]
③ B 도구 목록  →  MCP 서버 +1  [tools/list user-b 1번]
④ A 장바구니 2번  →  MCP 서버 +1  [resources/read user-a 1번]
      응답: {'cart': '타이레놀 1개, 판콜 1개'}
⑤ B 장바구니  →  MCP 서버 +1  [resources/read user-b 1번]
      응답: {'cart': '베아제 2개'}
      … 장바구니 유효 시간(5초)이 지나기를 기다림
⑥ 5.5초 뒤 A 장바구니, A 도구 목록  →  MCP 서버 +1  [resources/read user-a 1번]
⑦ A 새로고침 버튼(refresh=true)  →  MCP 서버 +1  [tools/list user-a 1번]
⑧ 비교용: 요청마다 새 Client로 3번  →  MCP 서버 +3  [tools/list user-a 3번]
⑨ A 로그아웃  →  MCP 서버 +0  [서버에 안 감]
      응답: 로그아웃 뒤 같은 세션으로 요청 → 401 로그인이 필요함

열린 세션 1개 (B만 남음)
```

터미널 B(호스트앱)

```text
[host] 호스트앱 시작: http://127.0.0.1:8020  (MCP 서버 http://127.0.0.1:8010/mcp)
[host] user-a 로그인: 세션 Client 열림
[host] user-b 로그인: 세션 Client 열림
[host] user-a 세션의 Client 닫힘
[host] user-b 세션의 Client 닫힘
```

확인할 점

| 단계 | 결과 | 이유 |
|---|---|---|
| ② | +0 | A의 Client 안에 도구 목록이 60초 동안 유효하게 남아 있음 |
| ③ | +1 | B는 자기 Client(자기 캐시)를 쓰므로 따로 받음. `public`이어도 사용자마다 Client가 다르면 같이 쓰지 않음 |
| ④, ⑤ | 내용이 다름 | 서버가 토큰으로 사용자를 알아보고 그 사람의 장바구니를 줌. `private`이라 섞일 일이 없음 |
| ⑥ | 장바구니만 +1 | 장바구니는 5초가 지나 다시 받고, 도구 목록은 60초 안이라 캐시에서 꺼냄 |
| ⑦ | +1 | `cache_mode="refresh"`는 유효 시간과 상관없이 새로 받음 |
| ⑧ | +3 | 요청마다 새 Client를 만들면 캐시도 매번 사라짐. 이 실습에서 피해야 할 방식 |
| ⑨ | 401 | 로그아웃하면 세션과 Client가 닫혀 같은 세션 ID로는 더 쓸 수 없음 |

## 실제 서비스로 옮길 때

| 항목 | 이 실습 | 실제 서비스 |
|---|---|---|
| 사용자 토큰 | `DEMO_USER_TOKENS` 표에 고정 | 로그인 때 인증 서버에서 받아 세션에 보관 |
| 서버의 토큰 확인 | `DemoTokenVerifier`가 표에서 찾음 | 인증 서버가 발급한 토큰을 검증(서명, 대상, 만료) |
| 백엔드 대수 | 1대 | 여러 대면 같은 사용자를 같은 백엔드로 보내야(스티키 세션) 캐시를 씀. 아니면 공유 저장소(`CacheConfig(store=..., partition=...)`)가 필요 |
| 세션 저장 위치 | 백엔드 메모리 | 세션 정보는 공유 저장소에 둘 수 있으나, 열린 Client는 그 백엔드 메모리에만 있음 |
| `public` 결과 공유 | 사용자마다 따로 받음(③) | 사용자 수가 많아 도구 목록 조회가 부담이면 공유 저장소와 `share_public=True`를 검토 |

## 문제가 생겼을 때

| 증상 | 확인할 내용 |
|---|---|
| 프론트엔드 흉내가 접속하지 못함 | 터미널 A(8010)와 터미널 B(8020)가 켜져 있는지 확인 |
| 서버나 호스트앱이 시작되지 않음 | 8010, 8020번 포트를 다른 프로그램이 쓰는지 확인. 바꿀 때는 세 파일의 주소를 함께 고침 |
| `ModuleNotFoundError: fastapi` | `python -m pip install -r cache_hints/requirements.txt` 실행 |
| 결과가 모두 +1 이상으로 나옴 | 서버가 2026-07-28 버전으로 연결되지 않았거나 `cache_hints`가 빠졌는지 확인 |

관련 교재: 15.MCP.md 2.2.7절(캐싱 ttlMs / cacheScope)  
참고: [MCP 스펙 2026-07-28 Caching](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching),
[Python SDK v2.3.0 Caching hints](https://github.com/modelcontextprotocol/python-sdk/blob/v2.3.0/docs/client/caching.md)
