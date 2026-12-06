# 실습 5. Tasks 확장

오래 걸리는 도구를 호출한 뒤 연결을 붙잡고 기다리면 클라이언트가 다른 일을 하기 어렵습니다. Tasks 실습은 먼저
작업 ID를 받고, 그 ID로 상태를 조회하다가 완료 결과를 받는 흐름을 보여 줍니다.

- [공용 설치와 전체 실행 순서](../../README.md)
- [상세 교재 3.5절](https://github.com/cna-bootcamp/aistudy/blob/main/agentic-ai/textbook/15.MCP.md#35-tasks-실습)

## 먼저 알아둘 점

Tasks는 코어 프로토콜이 아니라 공식 확장입니다. 이 예제는 Python SDK의 확장 프레임워크를 사용해 Tasks 흐름을
직접 구현합니다. 정식 구현 상태와 확인 날짜는 위 상세 교재에서 확인합니다.

## 파일 구성

| 파일 | 역할 |
|---|---|
| `../common/task_protocol.py` | 서버와 클라이언트가 함께 쓰는 작업 상태 모델 |
| `../server/tasks_extension.py` | 작업 생성, 조회와 취소 메서드 구현 |
| `../server/batch_server.py` | 오래 걸리는 배치 도구와 확장 등록 |
| `tasks_client_extension.py` | 작업 ID를 받고 완료까지 폴링하는 클라이언트 확장 |
| `client.py` | 완료, 실패, 취소와 확장 미사용 대조 실행 |

클라이언트가 서버를 자식 프로세스로 실행하므로 서버를 먼저 실행하지 않습니다.

## 실행

```powershell
# Windows PowerShell, hands-on/mcp에서 실행
./.venv/Scripts/python.exe tasks/client/client.py
```

```bash
# macOS와 Linux, hands-on/mcp에서 실행
./.venv/bin/python tasks/client/client.py
```

## 확인할 결과

프로그램은 다음 네 시나리오를 차례로 실행합니다.

| 시나리오 | 확인할 내용 |
|---|---|
| 완료 | `taskId`를 받은 뒤 `tasks/get`을 반복하고 `completed`와 최종 결과 확인 |
| 실패 | 작업 중 예외가 생기면 `failed`와 오류 결과 확인 |
| 취소 | `tasks/cancel` 뒤 `cancelled` 상태 확인 |
| 확장 미사용 | 확장을 선언하지 않은 클라이언트는 같은 도구의 동기 결과를 받음 |

`working`은 아직 처리 중이라는 뜻입니다. `completed`, `failed`, `cancelled`는 더 이상 폴링하지 않는 종료 상태입니다.
취소는 협조적으로 처리하므로 서버 구현이 취소 요청을 확인하고 작업을 멈춰야 합니다.

## 흐름 읽기

```text
클라이언트  → 서버  : tools/call로 배치 작업 시작
서버        → 클라이언트: taskId와 working 반환
클라이언트  → 서버  : tasks/get(taskId) 반복
서버        → 클라이언트: 현재 상태 또는 종료 결과 반환
```

확장을 사용하지 않는 대조 시나리오에서는 작업 ID가 아니라 도구의 최종 결과를 한 번에 받습니다. 같은 도구라도
클라이언트가 Tasks 확장을 선언했는지에 따라 응답 방식이 달라짐을 확인합니다.

## 문제 해결

| 증상 | 확인할 내용 |
|---|---|
| 작업 결과 타입을 처리하지 못함 | 클라이언트 확장이 등록됐는지 확인 |
| 폴링이 끝나지 않음 | 서버 작업이 종료 상태로 바뀌는지, 작업 ID가 같은지 확인 |
| 완료 결과가 오류로 처리됨 | 완료 응답에 구조화된 결과가 포함되는지 확인 |
| 모듈을 찾지 못함 | [공용 설치 절차](../../README.md)로 Tasks 요구사항 설치 |
