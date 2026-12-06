# 실습 4와 6. 변경 알림, 진행률과 로그

두 실습은 같은 서버를 사용하지만 알림이 도착하는 통로가 다릅니다. 리소스와 도구 목록이 바뀌었다는 알림은
구독 스트림으로 받고, 특정 도구 요청의 진행률과 로그는 그 요청의 응답 흐름으로 받습니다.

- [공용 설치와 전체 실행 순서](../../README.md)
- [상세 교재 3.4절](https://github.com/cna-bootcamp/aistudy/blob/main/agentic-ai/textbook/15.MCP.md#34-변경-알림-구독-실습)

## 파일 구성

| 파일 | 역할 |
|---|---|
| `../server/watch_server.py` | 메모 리소스, 도구 목록 변경, 진행률과 로그 발생 |
| `../server/data/notes.txt` | 리소스 변경을 확인할 로컬 메모 파일 |
| `client.py` | 변경 알림을 구독별로 나누어 수신 |
| `request_scoped_client.py` | 진행률과 로그의 수신 위치 및 구독 스트림 0건 확인 |

두 클라이언트 모두 같은 `watch_server.py`를 자식 프로세스로 실행합니다. 서버를 따로 띄우지 않습니다.

## 실습 4. 변경 알림 구독

### 실행

```powershell
# Windows PowerShell, hands-on/mcp에서 실행
./.venv/Scripts/python.exe subscriptions/client/client.py
```

```bash
# macOS와 Linux, hands-on/mcp에서 실행
./.venv/bin/python subscriptions/client/client.py
```

### 확인할 결과

- 구독 A는 메모 리소스 변경만 받습니다.
- 구독 B는 도구 목록 변경만 받습니다.
- 알림을 받으면 최신 내용을 다시 조회합니다. 알림 자체는 변경 사실을 알려 주는 신호입니다.
- 각 이벤트에 붙은 구독 ID를 이용해 어느 구독의 이벤트인지 구분합니다.

실행 중 `server/data/notes.txt`에 학습용 메모가 추가됩니다. 다시 실행하면 이전 실행에서 추가한 줄도 함께 보일 수 있습니다.

## 실습 6. 요청별 진행률과 로그

### 실행

```powershell
# Windows PowerShell, hands-on/mcp에서 실행
./.venv/Scripts/python.exe subscriptions/client/request_scoped_client.py
```

```bash
# macOS와 Linux, hands-on/mcp에서 실행
./.venv/bin/python subscriptions/client/request_scoped_client.py
```

### 확인할 결과

1. 진행률 콜백을 넣은 요청에서 진행률 4건을 받습니다.
2. 로그 수준을 지정한 요청에서 로그를 받습니다.
3. 진행률과 로그 때문에 구독 스트림의 이벤트 수가 늘지는 않습니다.
4. 실제 메모 변경을 일으키면 구독 스트림 이벤트가 1건 이상 들어옵니다.
5. 로그 수준을 지정하지 않은 대조 요청에서는 로그가 0건입니다.

이 예제는 Logging 기능의 전달 위치를 보여 주기 위해 로그 알림을 사용합니다. 신규 운영 구현에서는 stderr 또는
OpenTelemetry 같은 대안을 검토합니다.

## 두 통로 비교

| 확인 대상 | 수신 위치 | 예시 |
|---|---|---|
| 변경 알림 | `subscriptions/listen` 구독 스트림 | 리소스 변경, 도구 목록 변경 |
| 요청별 알림 | 해당 도구 요청의 응답 흐름 | 진행률, 요청 로그 |

## 문제 해결

| 증상 | 확인할 내용 |
|---|---|
| 구독 이벤트가 없음 | 구독 필터가 해당 변경 종류를 요청했는지 확인 |
| 진행률이 없음 | 도구 호출에 진행률 콜백이 전달됐는지 확인 |
| 로그가 없음 | 클라이언트가 로그 수준을 지정했는지 확인 |
| 메모 내용이 예상보다 많음 | `notes.txt`에 이전 실행 결과가 남아 있는지 확인 |
| 모듈을 찾지 못함 | [공용 설치 절차](../../README.md)로 구독 요구사항 설치 |
