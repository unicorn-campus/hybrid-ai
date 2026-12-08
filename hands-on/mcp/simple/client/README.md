# 실습 1과 2. 계산기(stdio)와 날씨(HTTP) MCP

계산기 예제는 MCP 서버가 도구, 리소스와 프롬프트를 제공하는 기본 구조를 보여 줍니다. 날씨 예제는 같은 방식으로
외부 HTTP API를 호출할 수 있음을 보여 줍니다.

- [공용 설치와 전체 실행 순서](../../README.md#가상환경-설정과-라이브러리-설치)
- [상세 교재 3.2절](https://github.com/cna-bootcamp/aistudy/blob/main/agentic-ai/textbook/15.MCP.md#32-간단한-mcp-구현)

## 파일 구성

| 파일 | 역할 |
|---|---|
| `../server/calc_server.py` | 사칙연산 도구, 계산 이력 리소스와 수학 프롬프트 제공 |
| `../server/weather_server.py` | wttr.in에서 현재 날씨와 3일 예보 조회(HTTP 서버, `http://127.0.0.1:8000/mcp`) |
| `client.py` | 계산기 서버의 도구, 리소스와 프롬프트 호출 |
| `weather_client.py` | HTTP로 날씨 서버에 접속해 도구 호출과 입력값 오류 확인 |

클라이언트는 서버 파일의 위치를 현재 파일 기준으로 계산합니다. 어느 작업 디렉터리에서 실행해도 서버 경로를 찾지만,
수업에서는 명령을 통일하기 위해 `hands-on/mcp`에서 실행합니다.

## 실행

계산기 클라이언트는 계산기 서버를 자식 프로세스로 실행하는 STDIO 방식입니다. 날씨 예제는 Streamable HTTP
방식이라 서버를 먼저 켜 두고, 다른 터미널에서 클라이언트를 실행합니다.

명령은 `hands-on/mcp`에서 [가상환경을 켠 상태](../../README.md#가상환경-설정과-라이브러리-설치)로 실행합니다. 터미널 A와 B 모두 가상환경을 켭니다.

```powershell
# 계산기(STDIO)
python simple/client/client.py

# 날씨(HTTP) 터미널 A: 서버를 켜 둠. 끌 때는 Ctrl+C
python simple/server/weather_server.py

# 날씨(HTTP) 터미널 B: 클라이언트 실행
python simple/client/weather_client.py
```

## 확인할 결과

계산기 실행에서는 다음 순서를 확인합니다.

1. `server/discover`로 서버 이름과 프로토콜 버전을 확인합니다.
2. `add`, `subtract`, `multiply`, `divide` 도구 목록을 읽습니다.
3. `add(3, 5)`가 `8.0`을 반환합니다.
4. 0으로 나누면 정상 결과가 아니라 오류 결과가 옵니다.
5. `calc://history`에서 앞서 실행한 계산 이력을 읽습니다.
6. 서버가 제공하는 수학 프롬프트를 조회합니다.

날씨 실행에서는 서울의 현재 날씨와 부산 예보가 표시됩니다. 서버 터미널에는 요청마다
`"POST /mcp HTTP/1.1" 200 OK` 줄이 찍힙니다. 모든 MCP 메시지가 `/mcp` 한 주소로 POST되기 때문입니다. `days=5` 요청은 허용 범위가 1일에서 3일이므로
검증 오류가 나와야 정상입니다. 이 실습만 외부 네트워크를 사용하며 API 키는 필요하지 않습니다.

## Claude Code에 날씨 서버 등록하기(선택)

Claude Code CLI가 설치되고 로그인된 환경에서만 진행합니다. HTTP 서버는 파이썬 경로 대신 주소로 등록합니다.
Claude Code가 서버를 대신 켜 주지 않으므로, 위 실행 절의 터미널 A처럼 날씨 서버를 먼저 켜 둡니다.

```bash
claude mcp add --transport http -s user weather http://127.0.0.1:8000/mcp
claude mcp list
claude mcp get weather
```

이전에 STDIO 방식으로 `weather`를 등록했다면 `claude mcp remove weather -s user`로 지운 뒤 다시 등록합니다.
등록 후 Claude Code에서 `/mcp`를 열어 `weather` 연결 상태를 확인합니다.

## 문제 해결

| 증상 | 확인할 내용 |
|---|---|
| MCP 모듈을 찾지 못함 | [공용 설치 절차](../../README.md#가상환경-설정과-라이브러리-설치)로 네 요구사항을 설치했는지 확인 |
| 서버가 응답하지 않음 | 계산기: 서버에 추가한 로그가 표준 출력이 아닌 표준 오류를 쓰는지 확인 |
| 날씨 서버에 접속하지 못함 | 터미널 A에서 `weather_server.py`가 켜져 있는지, 주소가 `http://127.0.0.1:8000/mcp`인지 확인 |
| 날씨 서버가 시작되지 않음 | 8000번 포트를 다른 프로그램이 쓰는지 확인. 바꿀 때는 서버 `PORT`와 클라이언트 `SERVER_URL`을 함께 고침 |
| 날씨가 늦거나 실패함 | 인터넷 연결과 wttr.in 상태를 확인하고 잠시 후 재시도 |
| Claude Code 연결 실패 | 날씨 서버가 켜져 있는지, `claude mcp get weather`의 주소가 맞는지 확인 |
