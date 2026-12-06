# 실습 2. 계산기와 날씨 MCP

계산기 예제는 MCP 서버가 도구, 리소스와 프롬프트를 제공하는 기본 구조를 보여 줍니다. 날씨 예제는 같은 방식으로
외부 HTTP API를 호출할 수 있음을 보여 줍니다.

- [공용 설치와 전체 실행 순서](../../README.md)
- [상세 교재 3.2절](https://github.com/cna-bootcamp/aistudy/blob/main/agentic-ai/textbook/15.MCP.md#32-간단한-mcp-구현)

## 파일 구성

| 파일 | 역할 |
|---|---|
| `../server/calc_server.py` | 사칙연산 도구, 계산 이력 리소스와 수학 프롬프트 제공 |
| `../server/weather_server.py` | wttr.in에서 현재 날씨와 3일 예보 조회 |
| `client.py` | 계산기 서버의 도구, 리소스와 프롬프트 호출 |
| `weather_client.py` | 날씨 도구 호출과 입력값 오류 확인 |

클라이언트는 서버 파일의 위치를 현재 파일 기준으로 계산합니다. 어느 작업 디렉터리에서 실행해도 서버 경로를 찾지만,
수업에서는 명령을 통일하기 위해 `hands-on/mcp`에서 실행합니다.

## 실행

### Windows PowerShell

```powershell
./.venv/Scripts/python.exe simple/client/client.py
./.venv/Scripts/python.exe simple/client/weather_client.py
```

### macOS와 Linux

```bash
./.venv/bin/python simple/client/client.py
./.venv/bin/python simple/client/weather_client.py
```

## 확인할 결과

계산기 실행에서는 다음 순서를 확인합니다.

1. `server/discover`로 서버 이름과 프로토콜 버전을 확인합니다.
2. `add`, `subtract`, `multiply`, `divide` 도구 목록을 읽습니다.
3. `add(3, 5)`가 `8.0`을 반환합니다.
4. 0으로 나누면 정상 결과가 아니라 오류 결과가 옵니다.
5. `calc://history`에서 앞서 실행한 계산 이력을 읽습니다.
6. 서버가 제공하는 수학 프롬프트를 조회합니다.

날씨 실행에서는 서울의 현재 날씨와 부산 예보가 표시됩니다. `days=5` 요청은 허용 범위가 1일에서 3일이므로
검증 오류가 나와야 정상입니다. 이 실습만 외부 네트워크를 사용하며 API 키는 필요하지 않습니다.

## Claude Code에 날씨 서버 등록하기(선택)

Claude Code CLI가 설치되고 로그인된 환경에서만 진행합니다. 다음 예시는 저장소 위치를 직접 찾아 절대 경로를 만듭니다.

### Windows PowerShell

저장소 안의 어느 폴더에서든 실행할 수 있습니다.

```powershell
$repo = git rev-parse --show-toplevel
$python = Join-Path $repo "hands-on/mcp/.venv/Scripts/python.exe"
$server = Join-Path $repo "hands-on/mcp/simple/server/weather_server.py"
$config = @{ type = "stdio"; command = $python; args = @($server) } | ConvertTo-Json -Compress

claude mcp add-json weather $config -s user
claude mcp list
claude mcp get weather
```

### macOS와 Linux

```bash
REPO_ROOT="$(git rev-parse --show-toplevel)"
PYTHON="$REPO_ROOT/hands-on/mcp/.venv/bin/python"
SERVER="$REPO_ROOT/hands-on/mcp/simple/server/weather_server.py"

claude mcp add-json weather \
  "{\"type\":\"stdio\",\"command\":\"$PYTHON\",\"args\":[\"$SERVER\"]}" \
  -s user
claude mcp list
claude mcp get weather
```

등록 후 Claude Code에서 `/mcp`를 열어 `weather` 연결 상태를 확인합니다.

## 문제 해결

| 증상 | 확인할 내용 |
|---|---|
| MCP 모듈을 찾지 못함 | [공용 설치 절차](../../README.md)로 네 요구사항을 설치했는지 확인 |
| 서버가 응답하지 않음 | 서버에 추가한 로그가 표준 출력이 아닌 표준 오류를 쓰는지 확인 |
| 날씨가 늦거나 실패함 | 인터넷 연결과 wttr.in 상태를 확인하고 잠시 후 재시도 |
| Claude Code 연결 실패 | `claude mcp get weather`의 Python과 서버 절대 경로 확인 |
