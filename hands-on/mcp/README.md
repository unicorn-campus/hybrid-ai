# MCP 실습

MCP 서버와 클라이언트가 요청과 응답을 주고받는 과정을 직접 실행해 확인하는 실습임.  
계산기처럼 단순한 호출부터 MRTR, 변경 알림, 진행률과 로그, 캐시 힌트, 오래 걸리는 작업(Tasks), CIMD 인가까지 차례로 실행함.

| 순서 | 실습 | 서버를 먼저 켜나 |
|---|---|---|
| 준비 | [가상환경 설정과 라이브러리 설치](#가상환경-설정과-라이브러리-설치) | 해당 없음 |
| 1 | [간단한 MCP 구현: stdio](#실습-1-간단한-mcp-구현-stdio) | 아니요(클라이언트가 서버를 띄움) |
| 2 | [간단한 MCP 구현: HTTP](#실습-2-간단한-mcp-구현-http) | 예(터미널 2개) |
| 3 | [MRTR 실습](#실습-3-mrtr-실습) | 아니요 |
| 4 | [변경 알림 구독 실습](#실습-4-변경-알림-구독-실습) | 아니요 |
| 5 | [진행률과 로그 알림](#실습-5-진행률과-로그-알림) | 아니요 |
| 6 | [캐시 힌트 실습](#실습-6-캐시-힌트-실습) | 예(터미널 3개) |
| 7 | [Tasks 실습](#실습-7-tasks-실습) | 아니요 |
| 8 | [CIMD 인가 실습](#실습-8-cimd-인가-실습) | 예(Docker 컨테이너 5개) |
| 추가 | [이미지 생성 MCP 개발](#추가-실습-이미지-생성-mcp-개발) | 아니요(API 키 필요) |

개념 설명은 아래 교재를 함께 참고함.  
[MCP 교재 3.1절부터 3.5절](https://github.com/cna-bootcamp/aistudy/blob/main/agentic-ai/textbook/15.MCP.md#31-개발-환경-설정)

## 가상환경 설정과 라이브러리 설치

### 준비 사항

- Python 3.11 이상
- 인터넷 연결: 라이브러리 설치와 실습 2(날씨)에 필요
- 실습 1 ~ 7에는 Docker, 데이터베이스, API 키가 필요 없음. 실습 8은 Docker Desktop이 필요함
- 모든 명령은 저장소의 `hands-on/mcp` 폴더에서 실행

### 1단계. 가상환경 만들고 켜기

가상환경은 이 실습 전용 Python 공간임. PC에 이미 깔린 다른 버전의 MCP 라이브러리와 섞이지 않게 막아 줌.

Windows PowerShell

```powershell
Set-Location hands-on/mcp
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\.venv\Scripts\Activate.ps1
```

`Set-ExecutionPolicy` 줄은 켜기 스크립트가 막히지 않게 하는 설정이며, 지금 연 창에만 적용되고 창을 닫으면 원래대로 돌아감.

macOS와 Linux

```bash
cd hands-on/mcp
python3 -m venv .venv
source .venv/bin/activate
```

켜지면 프롬프트 앞에 `(.venv)`가 붙음. 이 상태에서 `python`은 가상환경의 Python을 가리킴.  
**새 터미널을 열 때마다** 켜기 명령(`.\.venv\Scripts\Activate.ps1` 또는 `source .venv/bin/activate`)을 다시 실행함.  
가상환경은 처음 한 번만 만들면 되므로 `python -m venv .venv`는 다시 실행하지 않음.

### 2단계. 라이브러리 설치

가상환경을 켠 상태에서 실행함. 여기부터는 Windows와 macOS 명령이 같음.

```powershell
python -m pip install --upgrade pip
python -m pip install -r simple/client/requirements.txt
python -m pip install -r mrtr/client/requirements.txt
python -m pip install -r subscriptions/client/requirements.txt
python -m pip install -r tasks/client/requirements.txt
python -m pip install -r cache_hints/requirements.txt
```

### 3단계. 설치 확인

```powershell
python -c "import importlib.metadata as m; print(m.version('mcp'))"
```

`2.3.0`처럼 2로 시작하는 버전이 나오면 준비 완료. 아래 실습은 MCP Python SDK 2.3.0에서 실행을 확인함.

## 실습 1. 간단한 MCP 구현: stdio

### 무엇을 실습하나

- 계산기 서버가 MCP의 세 가지 기능인 도구(Tools), 리소스(Resources), 프롬프트(Prompts)를 제공하는 기본 구조
- 클라이언트가 서버를 자식 프로세스로 띄워 표준 입출력(stdio)으로 주고받는 방식이라 서버를 따로 켜지 않음
- 파일: `simple/server/calc_server.py`(서버), `simple/client/client.py`(클라이언트)

### 실행 방법

```powershell
python simple/client/client.py
```

### 실행 결과

```text
서버 연결 완료 (initialize 없이 바로 사용 — stateless)

=== 사용 가능한 도구 ===
  - add: 두 수를 더함.
  - subtract: 두 수를 뺌.
  - multiply: 두 수를 곱함.
  - divide: 두 수를 나눔. 0으로 나누면 ValueError 발생.

=== 도구 호출: add(3, 5) ===
  content          : 8.0
  structured_content: {'result': 8.0}

=== 도구 호출(에러): divide(1, 0) ===
  is_error: True
  메시지  : Error executing tool divide

=== 리소스 읽기: calc://history ===
  1. 3.0 + 5.0 = 8.0
2. 10.0 ÷ 3.0 = 3.3333333333333335

=== 프롬프트 조회: math_prompt ===
  다음 수학 문제를 단계별로 풀어주세요.
```

확인할 점

1. 도구 4개, 리소스 2개(`calc://history`, `calc://info`), 프롬프트 1개(`math_prompt`)가 목록에 나옴
2. `add(3, 5)`는 `8.0`을 돌려주고, `divide(1, 0)`은 정상 결과 대신 오류 결과(`is_error: True`)를 돌려줌
3. `calc://history`에 앞서 실행한 계산이 순서대로 쌓임

중간에 `ERROR Tool 'divide' raised an unexpected`로 시작하는 긴 오류 기록이 보여도 정상임.  
0으로 나누기를 일부러 실행한 단계에서 서버가 표준 오류로 남기는 기록이며, 프로그램은 끝까지 실행됨.

### Claude Code 또는 Codex에 등록(선택)

stdio 서버는 Claude Code나 Codex가 직접 실행함. 켜 둔 가상환경이 전달되지 않으므로 PC에 설치된 Python(호스트 Python)으로 실행함.  
그래서 호스트 Python에도 MCP 라이브러리가 있어야 함. 가상환경을 켜지 않은 새 터미널에서 한 번 설치함.

```powershell
python -m pip install -r simple/client/requirements.txt
```

macOS와 Linux는 `python` 대신 `python3`로 실행함.

아래 명령은 내 PC의 MCP 설정을 바꾸므로, 쓰는 도구의 명령 하나만 `hands-on/mcp`에서 실행함.

Windows PowerShell

```powershell
claude mcp add calc python "$PWD\simple\server\calc_server.py"
codex mcp add calc python "$PWD\simple\server\calc_server.py"
```

macOS와 Linux

```bash
claude mcp add calc python3 "$(pwd)/simple/server/calc_server.py"
codex mcp add calc python3 "$(pwd)/simple/server/calc_server.py"
```

서버 이름 뒤에 실행 명령과 인자를 바로 적으면 됨. `--`는 인자가 `-`로 시작할 때만 필요함.

등록한 뒤 「3 더하기 5를 계산기 도구로 계산해 줘」처럼 요청해 `add` 도구가 불리는지 확인함.  
Claude Code에서는 `/mcp`, Codex에서는 `codex mcp list`로 연결 상태를 볼 수 있음.

## 실습 2. 간단한 MCP 구현: HTTP

### 무엇을 실습하나

- 날씨 서버가 무료 예보 서비스 [wttr.in](https://wttr.in)을 불러 현재 날씨와 3일 예보를 돌려주는 구조
- Streamable HTTP 방식이라 서버를 먼저 켜 두고, 클라이언트가 주소(`http://127.0.0.1:8000/mcp`)로 접속함
- 모든 MCP 메시지가 `/mcp` 한 주소로 POST되는 것을 서버 기록으로 확인
- 파일: `simple/server/weather_server.py`(서버), `simple/client/weather_client.py`(클라이언트)

### 실행 방법

터미널 2개를 쓰며, **두 터미널 모두 가상환경을 켠 상태**여야 함.

```powershell
# 터미널 A: 서버를 켜 둠. 끌 때는 Ctrl+C
python simple/server/weather_server.py
```

```powershell
# 터미널 B: 클라이언트 실행
python simple/client/weather_client.py
```

### 실행 결과

터미널 B(클라이언트)

```text
서버 연결 완료: Weather

=== 도구 목록 ===
  - get_weather: 도시 이름으로 현재 날씨를 조회함. 예: get_weather("Seoul")
  - get_forecast: 도시의 일별 예보를 조회함. days는 1~3만 유효함 (wttr.in 제공 범위).

=== get_weather('Seoul') ===
  is_error: False
Chongdong, South Korea 현재 날씨
- 상태: Patchy rain nearby
- 기온: 7°C (체감 5°C)

=== get_forecast('Busan', days=2) ===
  is_error: False
Yangchong 2Dong 2일 예보
- 2026-12-08: Patchy rain nearby, 최저 11°C / 최고 14°C
- 2026-12-09: Patchy rain nearby, 최저 9°C / 최고 11°C

=== get_forecast('Busan', days=5)  → 검증 실패 기대 ===
  is_error: True
```

터미널 A(서버)

```text
[weather] HTTP 서버 시작: http://127.0.0.1:8000/mcp  (끄려면 Ctrl+C)
INFO:     127.0.0.1:53646 - "POST /mcp HTTP/1.1" 200 OK
```

확인할 점

1. 서울 현재 날씨와 부산 2일 예보가 나옴. 날씨 값과 지명 표기는 실행하는 날과 wttr.in 응답에 따라 다름
2. `days=5`는 허용 범위(1일에서 3일)를 넘으므로 오류 결과(`is_error: True`)가 나와야 정상
3. 서버 터미널에 요청마다 `"POST /mcp HTTP/1.1" 200 OK` 줄이 찍힘

### Claude Code 또는 Codex에 등록(선택)

HTTP 서버는 Python 경로 대신 주소로 등록함. 등록한 도구가 서버를 대신 켜 주지 않으므로 터미널 A의 서버를 켜 둔 채 진행함.

```powershell
claude mcp add --transport http weather http://127.0.0.1:8000/mcp
codex mcp add weather --url http://127.0.0.1:8000/mcp
```

등록한 뒤 「서울 날씨 알려 줘」처럼 요청해 `get_weather` 도구가 불리는지 확인함.

## 실습 3. MRTR 실습

### 무엇을 실습하나

- 여행 플래너 서버가 필요한 정보를 한 번에 받지 않고, 앞의 답을 보고 다음 질문을 만들어 단계별로 되묻는 흐름
- 서버가 「추가 입력 필요(`input_required`)」로 응답하면, 클라이언트가 답을 채워 새 요청으로 다시 보냄(MRTR)
- 서버는 진행 상태(`requestState`)를 암호화해 클라이언트에 맡기고, 돌려받을 때 변조, 만료, 요청 일치 여부를 확인
- 파일: `mrtr/server/travel_server.py`(서버), `mrtr/client/client.py`(클라이언트)

### 실행 방법

```powershell
python mrtr/client/client.py
```

서버가 질문할 때마다 콘솔에서 답을 직접 입력함. 예: 일본, 오사카, 3, 90, 미식, 1  
숫자가 아니거나 범위를 벗어난 값, 보기에 없는 스타일을 넣으면 다시 물어봄.

### 실행 결과

```text
=== plan_trip 호출 시작 (LLM이 채우는 인자는 traveler 하나뿐) ===

  [MRTR 라운드 1] 서버가 추가 입력을 요청함 (resultType=input_required)
    질문: 어느 국가, 어느 도시로 여행하시나요?
    필요 필드: ['country', 'city']
    - 여행할 국가 (예: 일본): 일본
    - 여행할 도시 (예: 오사카): 오사카
    -> accept 반환: {'country': '일본', 'city': '오사카'}

  [MRTR 라운드 2] 서버가 추가 입력을 요청함 (resultType=input_required)
    질문: 일본 오사카 여행의 기간(일)과 1인 예산(만원)을 알려주세요.
    필요 필드: ['days', 'budget_manwon']
    - 여행 기간(일) (1 ~ 30): 3
    - 1인 총예산(만원) (10 ~ 5000): 90
    -> accept 반환: {'days': 3, 'budget_manwon': 90}

  [MRTR 라운드 3] 서버가 추가 입력을 요청함 (resultType=input_required)
    질문: 3일 일정의 여행 스타일과 동행자 수를 알려주세요.
    필요 필드: ['style', 'companions']
    - 여행 스타일 ['휴양', '관광', '미식', '액티비티']: 미식
    - 동행자 수(본인 제외) (0 ~ 10): 1
    -> accept 반환: {'style': '미식', 'companions': 1}

=== 최종 결과 ===
  is_error: False
홍길동님을 위한 일정입니다.

=== 일본 오사카 3일 여행 일정 ===
```

확인할 점

1. 라운드 2의 질문에 라운드 1의 답(일본 오사카)이 들어감. 앞의 답이 있어야 다음 질문을 만들 수 있다는 뜻임
2. 세 라운드 뒤에 입력한 여행지의 일정이 나오면 정상

입력 줄 사이에 `[travel] 2단계 질문 생성` 같은 서버 기록이 섞여 보일 수 있음.  
서버가 표준 오류로 남기는 진행 기록이며, 라운드마다 처음부터 다시 계산하므로 같은 줄이 되풀이됨.  
시작할 때 `[travel] requestState 보호: 임시 키(ephemeral)` 줄이 보이는 것은 정상임.  
실습용 임시 암호화 키를 쓴다는 안내이며, 실제 운영에서는 `MCP_REQUEST_STATE_KEY` 환경변수로 키를 정함.

## 실습 4. 변경 알림 구독 실습

### 무엇을 실습하나

- `subscriptions/listen`으로 알림 통로(구독 스트림)를 열어 두고, 서버 쪽 변경을 알림으로 받는 흐름
- 구독 2개를 따로 엶. 구독 A는 메모 리소스(`watch://notes`) 변경만, 구독 B는 도구 목록 변경만 받음
- 알림에는 「바뀌었다」는 신호만 있으므로, 받은 뒤 최신 내용을 다시 조회함(리소스는 `resources/read`, 도구는 `tools/list`)
- 파일: `subscriptions/server/watch_server.py`(서버), `subscriptions/client/client.py`(클라이언트)

### 실행 방법

```powershell
python subscriptions/client/client.py
```

### 실행 결과

```text
[구독 A] 열림. 서버가 수락한 필터: ... resource_subscriptions=['watch://notes']
[구독 B] 열림. 서버가 수락한 필터: tools_list_changed=True ...

--- 변경 1: 메모 추가 (구독 A만 반응해야 함) ---
[구독 A] 이벤트 #1: ResourceUpdated ResourceUpdated(uri='watch://notes')
[구독 A] 재조회 결과:
[12:16:26] MCP 2026-07-28 학습 시작

--- 변경 2: 도구 추가 (구독 B만 반응해야 함) ---
[구독 B] 이벤트 #1: ToolsListChanged ToolsListChanged()
[구독 B] 재조회 결과: ['append_note', 'add_greeting_tool', 'remove_greeting_tool', 'long_task', 'greet_hong']

--- 변경 4: 도구 제거 (구독 B만 반응해야 함) ---
[구독 B] 이벤트 #2: ToolsListChanged ToolsListChanged()
[구독 B] 재조회 결과: ['append_note', 'add_greeting_tool', 'remove_greeting_tool', 'long_task']
```

확인할 점

1. 메모를 바꾸면 구독 A만, 도구를 더하거나 빼면 구독 B만 반응함
2. 알림을 받은 뒤 다시 조회한 결과에 바뀐 내용(새 메모 줄, `greet_hong` 도구의 추가와 제거)이 보임
3. 이벤트마다 어느 구독에서 왔는지(구독 A 또는 B) 구분됨

메모 시각은 실행할 때마다 다름. `[watch]`로 시작하는 줄은 서버가 표준 오류로 남기는 진행 기록임.

## 실습 5. 진행률과 로그 알림

### 무엇을 실습하나

- 진행률과 로그 알림은 구독 스트림이 아니라 **그 요청의 응답 흐름**으로 온다는 점
- 구독 스트림을 열어 둔 채 진행률과 로그를 내는 도구(`long_task`)를 호출하고, 구독 스트림에는 0건이 오는지 확인
- 진행률을 요청하지 않거나 로그 수준을 정하지 않으면 해당 알림이 오지 않는 것도 확인
- 파일: 실습 4와 같은 서버, `subscriptions/client/request_scoped_client.py`(클라이언트)

### 실행 방법

```powershell
python subscriptions/client/request_scoped_client.py
```

### 실행 결과

```text
[A] 진행률·로그 옵트인 상태로 long_task 호출
    [진행률] 1.0/4.0 - 1/4 단계 완료
    [로그  ] level=info data={'message': '단계 처리', 'step': 1, 'of': 4}
    ...
  → 진행률 수신 4건, 로그 수신 4건
  → 구독 스트림 수신 0건  (0이어야 정상)

[B] 진행률 옵트인 없이 같은 도구 호출 (progress_callback 미지정)
  → 진행률 수신 0건  (0이어야 정상)
  → 로그 수신 3건  (log_level은 여전히 유효하므로 >0)

[C] 실제 '변경'을 일으킴 (append_note)
  → 구독 스트림 수신 1건  (1 이상이어야 정상)

결론: 진행률·로그는 구독 스트림이 아니라 '그 요청의 응답 스트림'으로만 전달됨.

[D] log_level 미지정 클라이언트로 long_task 호출
  → 로그 수신 0건  (0이어야 정상)
```

확인할 점

1. [A]에서 진행률 4건과 로그 4건을 받는 동안 구독 스트림은 0건임
2. [B]처럼 진행률을 요청하지 않으면 진행률은 0건, [D]처럼 로그 수준을 정하지 않으면 로그는 0건임
3. [C]처럼 실제 변경(메모 추가)이 생길 때만 구독 스트림이 반응함

## 실습 6. 캐시 힌트 실습

### 무엇을 실습하나

- 프론트엔드의 요청을 받는 백엔드(호스트앱)가 MCP 서버를 쓰는 구조에서 캐시 힌트(`ttlMs`, `cacheScope`)가 동작하는 모습
- 서버는 `cache_hints`로 메서드별 유효 시간과 공유 범위만 정하고, 호스트앱에는 캐시 코드가 없음
- 호스트앱은 로그인한 사용자마다 MCP `Client`를 하나 만들어 세션 동안 살려 둠. 요청마다 새로 만드는 방식과 서버 처리 횟수를 비교
- 파일: `cache_hints/server/drug_server.py`(서버), `cache_hints/host/host_app.py`(호스트앱),
  `cache_hints/frontend/frontend_sim.py`(프론트엔드 흉내)

### 실행 방법

터미널 3개를 쓰며, **세 터미널 모두 가상환경을 켠 상태**여야 함.

```powershell
# 터미널 A: MCP 서버(8010번 포트)
python cache_hints/server/drug_server.py
```

```powershell
# 터미널 B: 호스트앱 백엔드(8020번 포트)
python cache_hints/host/host_app.py
```

```powershell
# 터미널 C: 프론트엔드 흉내(10초쯤 걸림)
python cache_hints/frontend/frontend_sim.py
```

### 실행 결과

터미널 C(프론트엔드 흉내)

```text
로그인 완료: user-a, user-b (열린 세션 2개)

① A 도구 목록  →  MCP 서버 +1  [tools/list user-a 1번]
② A 도구 목록 2번 더  →  MCP 서버 +0  [서버에 안 감]
③ B 도구 목록  →  MCP 서버 +1  [tools/list user-b 1번]
④ A 장바구니 2번  →  MCP 서버 +1  [resources/read user-a 1번]
      응답: {'cart': '타이레놀 1개, 판콜 1개'}
⑤ B 장바구니  →  MCP 서버 +1  [resources/read user-b 1번]
      응답: {'cart': '베아제 2개'}
⑥ 5.5초 뒤 A 장바구니, A 도구 목록  →  MCP 서버 +1  [resources/read user-a 1번]
⑦ A 새로고침 버튼(refresh=true)  →  MCP 서버 +1  [tools/list user-a 1번]
⑧ 비교용: 요청마다 새 Client로 3번  →  MCP 서버 +3  [tools/list user-a 3번]
⑨ A 로그아웃  →  MCP 서버 +0  [서버에 안 감]
      응답: 로그아웃 뒤 같은 세션으로 요청 → 401 로그인이 필요함
```

확인할 점

1. ②처럼 같은 사용자의 반복 요청은 `+0`이 나옴. 호스트앱 안 그 사용자의 `Client`가 캐시에서 꺼냄
2. ④와 ⑤의 장바구니 내용이 사용자마다 다름. `private` 결과는 사용자끼리 섞이지 않음
3. ⑥에서 유효 시간 5초가 지난 장바구니만 다시 받고, 60초짜리 도구 목록은 캐시에서 꺼냄
4. ⑧처럼 요청마다 새 `Client`를 만들면 3번 모두 서버로 감. 캐시가 `Client`와 함께 매번 사라지기 때문임

단계별 이유와 실제 서비스로 옮길 때 바꿀 점은 [실습 6 안내](cache_hints/README.md)에 있음.

## 실습 7. Tasks 실습

### 무엇을 실습하나

- 오래 걸리는 작업을 요청하면 결과 대신 작업 번호(`taskId`)를 먼저 받고, 그 번호로 상태를 조회(`tasks/get`)하는 흐름
- 완료(`completed`), 실패(`failed`), 취소(`cancelled`)를 상태별로 처리
- Tasks는 코어 규칙이 아닌 공식 확장이라 SDK에 기본 구현이 없음. 확장 API로 직접 구현한 코드를 실행
- 파일: `tasks/server/batch_server.py`, `tasks/server/tasks_extension.py`(서버), `tasks/client/client.py`(클라이언트)

### 실행 방법

```powershell
python tasks/client/client.py
```

### 실행 결과

```text
[시나리오 1] 완료 — taskId 발급 → tasks/get 폴링 → completed
  [tasks] 작업 핸들 수신: taskId=task-a7c9cc510d45 status=working pollInterval=300ms
  [tasks] 폴링 #1: status=working (1/4 처리 중)
  [tasks] 폴링 #4: status=completed (작업이 완료되었습니다.)
  최종 결과   : 배치 완료: 4건 처리

[시나리오 2] 실패 — 2번째 항목에서 예외 → failed
  [tasks] 폴링 #2: status=failed (2번째 항목 처리 중 오류 발생)
  최종 결과   : [작업 실패] 2번째 항목 처리 중 오류 발생

[시나리오 3] 취소 — 작업 핸들만 받고 tasks/cancel 호출
  취소 요청 : status=cancelled (클라이언트 요청으로 취소되었습니다.)

[시나리오 4] 대조 — 확장을 선언하지 않으면 같은 도구가 동기 실행됨
  결과: 배치 완료: 3건 처리

모든 시나리오 완료
```

확인할 점

1. 시나리오 1에서 `working`이 몇 번 이어진 뒤 `completed`와 최종 결과가 나옴
2. 시나리오 2와 3에서 `failed`와 `cancelled`가 나오면 더 이상 조회하지 않음
3. 시나리오 4처럼 클라이언트가 확장을 선언하지 않으면 같은 도구가 끝날 때까지 기다리는 일반 호출로 동작함

`taskId` 값은 실행할 때마다 다름.  
시나리오 2에서 `RuntimeError: 2번째 항목 처리 중 오류 발생` 오류 기록이 보이는 것은 실패를 일부러 일으킨 결과라 정상임.

## 실습 8. CIMD 인가 실습

### 무엇을 실습하나

- client_id를 미리 등록하지 않은 Public Client가 앱 정보 문서 주소(URL)를 client_id로 보내 인가를 받는 흐름
- 인가 서버가 문서를 직접 가져와 `client_id`와 `redirect_uri`를 확인하고, PKCE로 토큰을 발급하는 과정
- MCP 서버가 JWT의 서명, `iss`, `aud`, `scope`, `sub`를 확인하고 사용자 건강 정보를 반영해 상비약을 추천
- 호스트앱, 인가 서버, MCP 서버, 앱 정보 문서 웹서버를 모두 PC의 Docker 컨테이너로 실행
- 파일: `cimd_auth/` 폴더(`compose.yaml`, `auth/`, `mcp_server/`, `host/`, `appinfo/`)

### 실행 방법

Docker Desktop을 켜고, 실습 6 서버가 켜져 있으면 먼저 끔(같은 포트 사용).

```powershell
cd cimd_auth
docker compose up -d --build
```

브라우저에서 `http://localhost:8020`을 열고 **로그인**을 누름.  
데모 사용자는 `user-a`, `user-b`이고 비밀번호는 사용자 ID와 같음.  
확인 방법과 사용자별 건강 정보는 [실습 8 안내의 데모 사용자](cimd_auth/README.md#데모-사용자)에 있음.

### 실행 결과

`user-a`(아세트아미노펜 알레르기)로 로그인해 `두통`을 넣은 결과

```text
[두통] 상비약 추천 (사용자: user-a)
건강 정보 반영: 아세트아미노펜 알레르기
- 애드빌정: 진통, 소염 (성분: 이부프로펜) / 주의: 공복 복용을 피함. 위장 질환이 있으면 상담
- 탁센: 진통, 소염 (성분: 나프록센) / 주의: 위장 질환이 있으면 상담
제외: 타이레놀정(아세트아미노펜)
```

단계별 로그(① ~ ⑪), 실패 확인 6가지, 교육용 단순화는 [실습 8 안내](cimd_auth/README.md)에 있음.

## 추가 실습: 이미지 생성 MCP 개발

### 무엇을 실습하나

- MCP 서버가 외부 AI 서비스(OpenAI 이미지 API)와 연결되는 구조
- 텍스트로 이미지를 만들거나 기존 이미지를 편집하고, 결과를 로컬 파일로 저장
- 기본 실습과 달리 OpenAI API 키가 필요하며 실제 호출 비용이 생길 수 있음

### 실행 방법

가상환경을 켠 상태에서 라이브러리를 추가로 설치함.

```powershell
python -m pip install -r gpt-images/requirements.txt
```

API 키는 대화창이나 도구 인자로 넘기지 않고, `gpt-images/.env` 파일 또는 `OPENAI_API_KEY` 환경변수에 직접 넣음.  
서버 실행, Claude Code와 Codex 등록, 결과 파일 위치는 [GPT Image MCP 안내](gpt-images/README.md)를 따름.  
서버를 처음부터 만들어 보는 지시문은 [GPT Image MCP 개발 프롬프트](gpt-images/PROMPT.md)에 있음.

### 실행 결과

실제 이미지 생성은 비용이 들어 이 안내를 만들 때 실행하지 않음.  
확인한 범위(도구 2개, 리소스 2개, 프롬프트 3개 목록 조회와 API 키가 없을 때의 안내)는
[GPT Image MCP 안내의 검증 범위](gpt-images/README.md#검증-범위)에 있음.

## 문제가 생겼을 때

| 증상 | 확인할 내용 |
|---|---|
| `python`이 가상환경을 가리키지 않음 | 프롬프트 앞에 `(.venv)`가 있는지 확인. 없으면 켜기 명령을 다시 실행. Windows는 `(Get-Command python).Source`, macOS는 `which python`으로 경로 확인 |
| `Activate.ps1`을 실행할 수 없다는 오류 | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force`를 먼저 실행 |
| `ModuleNotFoundError` | 가상환경을 켠 상태에서 [2단계 라이브러리 설치](#2단계-라이브러리-설치)를 다시 실행 |
| 실습 2에서 서버에 접속하지 못함 | 터미널 A의 서버가 켜져 있는지, 주소가 `http://127.0.0.1:8000/mcp`인지 확인 |
| 실습 2 서버가 시작되지 않음 | 8000번 포트를 다른 프로그램이 쓰는지 확인. 바꿀 때는 서버의 `PORT`와 클라이언트의 `SERVER_URL`을 함께 고침 |
| 날씨가 늦거나 실패함 | 인터넷 연결과 wttr.in 상태를 확인하고 잠시 뒤 다시 실행 |
| 실습 6이 접속하지 못함 | 터미널 A(8010번 포트)와 터미널 B(8020번 포트)가 모두 켜져 있는지 확인 |
| 실습 8 컨테이너가 시작되지 않음 | Docker Desktop이 켜져 있는지, 8010, 8020, 9000번 포트를 다른 프로그램이 쓰는지 확인 |
| stdio 서버에 로그를 추가했더니 멈춤 | stdio에서 표준 출력은 MCP 메시지 통로임. 로그는 표준 오류(`sys.stderr`)로 씀 |

실습별 파일 구성과 흐름은 각 폴더의 안내에서 더 자세히 볼 수 있음.

- [실습 1과 2: 계산기와 날씨](simple/client/README.md)
- [실습 3: MRTR 여행 플래너](mrtr/client/README.md)
- [실습 4와 5: 변경 알림, 진행률과 로그](subscriptions/client/README.md)
- [실습 6: 캐시 힌트](cache_hints/README.md)
- [실습 7: Tasks 확장](tasks/client/README.md)
- [실습 8: CIMD 인가](cimd_auth/README.md)
