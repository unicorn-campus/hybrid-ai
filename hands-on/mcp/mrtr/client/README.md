# 실습 3. MRTR 여행 플래너

여행지를 알아야 그 도시에 맞는 기간과 예산을 물을 수 있습니다. 이 예제는 필요한 답을 한 단계씩 받고,
앞의 답으로 다음 질문을 만드는 MRTR(Multi Round-Trip Requests) 흐름을 보여 줍니다.

- [공용 설치와 전체 실행 순서](../../README.md)
- [상세 교재 3.3절](https://github.com/cna-bootcamp/aistudy/blob/main/agentic-ai/textbook/15.MCP.md#33-mrtr-실습)

## 실행 흐름

| 라운드 | 서버가 묻는 내용 | 앞 답이 필요한 이유 |
|---|---|---|
| 1 | 국가와 도시 | 다음 질문에 여행지를 넣기 위해 필요 |
| 2 | 여행 기간과 1인 예산 | 도시를 알아야 구체적으로 질문 가능 |
| 3 | 여행 스타일과 동행자 수 | 기간을 알아야 일정의 조건을 정할 수 있음 |

서버가 추가 정보가 필요하다고 응답하면 앱이 사용자에게 묻습니다. 앱은 받은 답과 원래 도구 요청을 함께 다시 보내므로
서버가 같은 여행 계획 작업을 이어갈 수 있습니다.

## 파일 구성

| 파일 | 역할 |
|---|---|
| `../server/travel_server.py` | 단계별 질문, `Resolve`, `Elicit`와 `requestState` 보호 구현 |
| `client.py` | 사용자 답 수집, 자동 입력과 거절 분기, 라운드 출력 |

클라이언트가 서버를 자식 프로세스로 실행하므로 서버를 먼저 실행하지 않습니다.

## 실행

다음 명령은 `hands-on/mcp`에서 실행합니다.

### Windows PowerShell

```powershell
./.venv/Scripts/python.exe mrtr/client/client.py --auto
./.venv/Scripts/python.exe mrtr/client/client.py --interactive
./.venv/Scripts/python.exe mrtr/client/client.py --decline
```

### macOS와 Linux

```bash
./.venv/bin/python mrtr/client/client.py --auto
./.venv/bin/python mrtr/client/client.py --interactive
./.venv/bin/python mrtr/client/client.py --decline
```

| 모드 | 용도 |
|---|---|
| `--auto` | 준비된 답으로 전체 세 라운드를 빠르게 확인 |
| `--interactive` | 여행지, 예산과 스타일을 직접 입력 |
| `--decline` | 마지막 질문을 거절했을 때의 처리 확인 |

처음에는 `--auto`를 실행합니다. 서버 연결 뒤 세 질문과 답이 순서대로 표시되고, 마지막에 오사카 여행 일정이 나오면
정상입니다. `--decline`에서는 오류가 아니라 일정 생성을 중단했다는 결과가 나와야 합니다.

## requestState를 쓰는 이유

서버가 여행지 답을 받은 뒤 예산을 물을 때, 앞 단계 상태를 암호화해 `requestState`로 보냅니다. 앱은 이 값을
해석하거나 바꾸지 않고 다음 사용자 답과 함께 그대로 돌려줍니다. 서버는 상태가 변조되지 않았는지, 만료되지 않았는지,
같은 요청에서 만든 값인지 확인한 뒤 여행지와 새 예산 답을 연결합니다.

이 예제의 Python SDK는 AES-256-GCM으로 상태를 보호합니다. 이는 이 SDK 예제의 선택이며 MCP가 모든 구현에
같은 알고리즘을 강제한다는 뜻은 아닙니다.

고정 키가 없으면 단일 프로세스 학습용 임시 키를 사용합니다. API 키나 사용자 인증은 필요하지 않습니다.

## 확인할 결과

1. 도구 입력 목록에는 모델이 채울 `traveler`만 표시됩니다.
2. 여행지, 기간과 예산, 스타일과 동행자 질문이 세 라운드로 나옵니다.
3. 앱은 각 답을 받은 뒤 같은 도구 요청을 새 JSON-RPC ID로 다시 보냅니다.
4. 모든 답을 모으면 최종 일정이 표시됩니다.

## 문제 해결

| 증상 | 확인할 내용 |
|---|---|
| 라운드 상한 오류 | 질문 의존성이 끝나는지 확인. 기본 상한 안에서 세 라운드가 끝나야 함 |
| 같은 질문이 반복됨 | 질문 문구와 `requestState`가 라운드 사이에 일관되게 전달되는지 확인 |
| 서버 재시작 뒤 이전 상태 검증 실패 | 임시 키는 프로세스를 다시 시작하면 바뀌므로 정상 동작 |
| 모듈을 찾지 못함 | [공용 설치 절차](../../README.md)로 MRTR 요구사항 설치 |
