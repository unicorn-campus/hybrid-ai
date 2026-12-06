# MCP 실습 시작하기

이 실습은 MCP 서버와 클라이언트가 요청과 응답을 주고받는 과정을 직접 확인하기 위해 준비했습니다.
계산기처럼 단순한 호출부터 여러 번 질문하는 MRTR, 알림, 오래 걸리는 Tasks까지 차례로 실행합니다.

각 클라이언트는 해당 실습의 서버를 자식 프로세스로 실행합니다. 서버를 별도 터미널에서 먼저 실행할 필요가 없습니다.

## 준비 사항

- Python 3.11 이상 권장
- 인터넷 연결은 패키지 설치와 날씨 실습에 필요
- 기본 여섯 실습에는 Docker, 데이터베이스와 API 키가 필요하지 않음
- 추가 이미지 실습에는 OpenAI API 키와 인터넷 연결이 필요하며 호출 비용이 발생할 수 있음
- 명령을 시작하는 위치: 이 저장소의 `hands-on/mcp` 폴더

네 실습은 MCP Python SDK 2.x 계열을 사용합니다. 하나의 공용 가상환경에 요구사항을 함께 설치하면 됩니다.
아래 여섯 진입점은 MCP Python SDK 2.3.0 환경에서 실행을 확인했습니다.

### Windows PowerShell

저장소 루트에서 다음 명령을 실행합니다.

```powershell
Set-Location hands-on/mcp
python -m venv .venv
./.venv/Scripts/python.exe -m pip install --upgrade pip
./.venv/Scripts/python.exe -m pip install `
  -r simple/client/requirements.txt `
  -r mrtr/client/requirements.txt `
  -r subscriptions/client/requirements.txt `
  -r tasks/client/requirements.txt
```

PowerShell 실행 정책을 바꾸거나 가상환경을 활성화하지 않아도 됩니다. 아래처럼 가상환경의 Python을 직접 실행합니다.

### macOS와 Linux

저장소 루트에서 다음 명령을 실행합니다.

```bash
cd hands-on/mcp
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install \
  -r simple/client/requirements.txt \
  -r mrtr/client/requirements.txt \
  -r subscriptions/client/requirements.txt \
  -r tasks/client/requirements.txt
```

## 실습 실행 순서

다음 명령은 모두 `hands-on/mcp`에서 실행합니다.

| 순서 | 실습 | 성공하면 보이는 내용 |
|---|---|---|
| 1 | 계산기 | 도구 목록, 계산 결과, 오류 처리, 리소스와 프롬프트 |
| 2 | 날씨 | 서울 현재 날씨와 부산 예보, 잘못된 일수의 검증 오류 |
| 3 | MRTR | 여행지, 예산, 스타일을 차례로 묻는 세 라운드와 최종 일정 |
| 4 | 변경 알림 | 리소스 변경과 도구 목록 변경을 구독별로 나누어 수신 |
| 5 | 진행률과 로그 | 요청 응답에서 알림 수신, 구독 스트림 수신 0건 확인 |
| 6 | Tasks | 완료, 실패, 취소와 확장 미사용 대조 시나리오 |

### Windows PowerShell

```powershell
./.venv/Scripts/python.exe simple/client/client.py
./.venv/Scripts/python.exe simple/client/weather_client.py
./.venv/Scripts/python.exe mrtr/client/client.py --auto
./.venv/Scripts/python.exe subscriptions/client/client.py
./.venv/Scripts/python.exe subscriptions/client/request_scoped_client.py
./.venv/Scripts/python.exe tasks/client/client.py
```

### macOS와 Linux

```bash
./.venv/bin/python simple/client/client.py
./.venv/bin/python simple/client/weather_client.py
./.venv/bin/python mrtr/client/client.py --auto
./.venv/bin/python subscriptions/client/client.py
./.venv/bin/python subscriptions/client/request_scoped_client.py
./.venv/bin/python tasks/client/client.py
```

날씨 실습은 무료 서비스인 [wttr.in](https://wttr.in)에 연결합니다. API 키는 필요하지 않지만 인터넷 연결이나
서비스 상태에 따라 응답이 늦거나 실패할 수 있습니다.

## 실습별 상세 안내

- [계산기와 날씨](simple/client/README.md)
- [MRTR 여행 플래너](mrtr/client/README.md)
- [변경 알림과 요청별 진행률 및 로그](subscriptions/client/README.md)
- [Tasks 확장](tasks/client/README.md)

### 추가 실습: 이미지 생성과 편집

[GPT Image MCP](gpt-images/README.md)는 MCP 서버가 외부 이미지 API와 연결되는 과정을 다룸.

기본 실습의 공용 가상환경을 만든 뒤 다음 의존성만 추가 설치함.

```powershell
# Windows PowerShell
./.venv/Scripts/python.exe -m pip install -r gpt-images/requirements.txt
```

```bash
# macOS와 Linux
./.venv/bin/python -m pip install -r gpt-images/requirements.txt
```

서버 개발 지시문은 [GPT Image MCP 개발 프롬프트](gpt-images/PROMPT.md)에서 확인 가능.

API 키는 대화창에 입력하지 않고 `gpt-images/.env` 또는 `OPENAI_API_KEY` 환경변수에 직접 설정함.

전체 개념 설명은
[MCP 교재 3.1절부터 3.5절](https://github.com/cna-bootcamp/aistudy/blob/main/agentic-ai/textbook/15.MCP.md#31-개발-환경-설정)을
함께 참고합니다.

## MRTR 실행 모드

MRTR은 같은 프로그램을 세 가지 방식으로 실행할 수 있습니다.

```text
--auto         준비된 답으로 세 라운드를 자동 실행
--interactive  여행지, 예산과 스타일을 콘솔에서 직접 입력
--decline      마지막 질문을 거절했을 때의 분기 확인
```

`--auto`가 기본 모드입니다. 처음에는 자동 모드로 전체 흐름을 확인한 뒤 다른 모드를 실행하는 편이 쉽습니다.

## 문제가 생겼을 때

1. 현재 위치가 `hands-on/mcp`인지 확인합니다.
2. 명령 앞의 Python 경로가 `.venv`를 가리키는지 확인합니다.
3. `ModuleNotFoundError`가 나오면 네 `requirements.txt` 설치 명령을 다시 실행합니다.
4. STDIO 서버의 표준 출력은 프로토콜 통로입니다. 서버 로그를 추가할 때는 표준 오류를 사용합니다.
