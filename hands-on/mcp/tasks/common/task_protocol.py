"""Tasks 확장의 공통 와이어 타입 (서버·클라이언트 공용)

MCP 2026-07-28에서 Tasks는 코어 프로토콜이 아니라 **공식 확장**임
(식별자: io.modelcontextprotocol/tasks).

중요: 파이썬 SDK 2.0.0에는 이 확장의 구현이 **포함되어 있지 않음**.
      (mcp_types에 Task/CreateTaskResult 등이 있으나 2025-11-25 실험 버전용 타입임)
      따라서 이 예제는 SDK가 제공하는 확장 프레임워크
        - 서버: mcp.server.extension.Extension / MethodBinding
        - 클라이언트: mcp.client.extension.ClientExtension / ResultClaim
      위에 Tasks를 **직접 구현**함. 확장을 만드는 방법 자체가 학습 목표임.

[이 파일이 하는 일]
  서버와 클라이언트가 주고받는 메시지의 '모양(타입)'을 한곳에 모아 정의함.
  양쪽이 같은 정의를 가져다 쓰므로 "서버는 이렇게 보냈는데 클라이언트는 다르게 읽는" 어긋남이 생기지 않음.
  이 파일에는 실행되는 처리 로직이 없고, 데이터의 모양과 상수만 있음.

[다른 파일과의 관계]
  task_protocol.py  ← 맨 아래 바탕 (이 파일)
     ├─ server/tasks_extension.py            : 이 타입으로 응답을 만들어 보냄
     │     └─ server/batch_server.py         : 위 확장을 서버에 등록해 사용함
     └─ client/tasks_client_extension.py     : 이 타입으로 응답을 읽고 폴링함
           └─ client/client.py               : 위 확장을 붙여 4가지 시나리오를 실행함

[작업의 한살이 (처리 흐름)]
  1) 클라이언트가 tools/call 을 보냄 (Tasks 확장을 선언한 상태)
  2) 서버가 최종 결과 대신 TaskCreatedResult(작업 번호표)를 즉시 돌려주고, 실제 일은 뒤에서 계속함
  3) 클라이언트가 pollIntervalMs 간격으로 tasks/get 을 보내 TaskStateResult(현재 상태)를 받음
  4) 상태가 종료 상태(completed, failed, cancelled)가 되면 폴링을 멈춤
  5) 원하면 도중에 tasks/cancel 로 취소를 요청할 수 있음 (요청 접수일 뿐, 중단 보장은 아님)

[관련 교재] 15.MCP.md 2.2.1절(resultType), 2.2.4절(확장 협상), 2.6절(확장과 Tasks), 3.5절(Tasks 실습)

[와이어 형태]
  tools/call 응답(작업 생성):
    { "resultType": "task", "taskId": "...", "status": "working",
      "ttlMs": 600000, "pollIntervalMs": 300 }

  tasks/get 요청/응답(폴링):
    -> { "method": "tasks/get", "params": { "taskId": "..." } }
    <- { "resultType": "complete", "taskId": "...", "status": "completed",
         "result": { ...원래 tools/call 결과... } }

  tasks/cancel 요청/응답(협조적 취소):
    -> { "method": "tasks/cancel", "params": { "taskId": "..." } }
    <- { "resultType": "complete", "taskId": "...", "status": "cancelled" }

모델은 모두 mcp_types.Result / RequestParams를 상속하므로
snake_case 필드가 자동으로 camelCase 와이어 키로 직렬화됨.
(파이썬 코드에서는 task_id 로 쓰고, 선 위로 나갈 때는 taskId 로 바뀐다는 뜻임)
"""

# 아래 줄은 파이썬이 클래스와 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정임.
# 실제 타입은 필요한 쪽(여기서는 메시지 형식을 검사하는 pydantic)이 나중에 해석함.
# 그래서 클래스가 아직 다 만들어지기 전에 그 클래스 이름을 힌트로 써도 오류가 나지 않음.
from __future__ import annotations

# Any: 어떤 타입이든 허용한다는 힌트.
# Literal: "이 값 중 하나만 가능"이라고 못 박는 힌트 (예: Literal["task"]는 문자열 "task"만 허용).
from typing import Any, Literal

# mcp_types: MCP 메시지 타입 모음 패키지. Result, Request, RequestParams 같은 기본 틀이 들어 있음.
import mcp_types as types

#: 확장 식별자. capabilities.extensions 아래에 광고됨.
#   클라이언트와 서버가 "우리 둘 다 Tasks 확장을 쓸 수 있음"을 서로 알릴 때 이 이름표를 씀 (교재 2.2.4절).
#   '도메인 역순/이름' 형태이고, 반드시 앞부분(prefix)이 있어야 한다는 것이 스펙 규칙임.
EXTENSION_ID = "io.modelcontextprotocol/tasks"

#: tools/call 응답에서 '작업 핸들'을 나타내는 resultType. 코어 어휘(complete/input_required)와 겹치면 안 됨.
#   resultType은 "이 응답이 어떤 종류인가"를 알려 주는 꼬리표임 (교재 2.2.1절).
#   일반 응답은 "complete"이고, 이 확장은 "task"라는 새 꼬리표를 추가로 씀.
TASK_RESULT_TYPE = "task"

#: 작업 상태. completed/failed/cancelled는 종료 상태임.
#   working        : 서버가 아직 일하는 중
#   input_required : 사용자 입력이 더 필요함 (이 예제에서는 쓰지 않고 이름만 정의함)
#   completed      : 정상 끝남. result에 최종 결과가 있음
#   failed         : 중간에 오류가 남. error에 이유가 있음
#   cancelled      : 취소됨
TaskStatus = Literal["working", "input_required", "completed", "failed", "cancelled"]
# 종료 상태 모음. 폴링 반복문이 "이제 그만 물어봐도 되는가"를 판단할 때 씀.
# frozenset은 '내용을 바꿀 수 없는 집합'이고, 집합이라 `상태 in 모음` 확인이 빠름.
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


# 작업 핸들 응답의 모양. 서버가 tools/call에 대한 답으로 보냄 (서버가 만들고 클라이언트가 읽음).
# pydantic 모델(필드 이름과 타입을 적어 두면 값 검사와 JSON 변환을 자동으로 해 주는 클래스)임.
# mcp_types.Result를 물려받아서 snake_case 필드(task_id)가 camelCase(taskId)로 직렬화됨.
class TaskCreatedResult(types.Result):
    """tools/call 응답: 최종 결과 대신 돌려주는 작업 핸들.

    와이어: {"resultType":"task","taskId":...,"status":...,"ttlMs":...,"pollIntervalMs":...}
    """

    # 항상 "task". 클라이언트 SDK가 이 값을 보고 "아, 확장이 처리할 응답이네" 하고 알아봄.
    result_type: Literal["task"] = "task"
    # 이 작업의 번호표. 이후 tasks/get, tasks/cancel 때 같은 번호를 다시 보내야 함.
    task_id: str
    # 만들어진 직후이므로 기본값은 working.
    status: TaskStatus = "working"
    # 사람이 읽는 짧은 상태 설명. 없으면 None.
    status_message: str | None = None
    # 서버가 작업 기록을 보관하겠다고 알리는 시간(밀리초). 600_000ms = 10분. (숫자의 _는 읽기 편하라고 넣은 구분자)
    ttl_ms: int = 600_000
    # "다음 상태 확인은 이만큼(밀리초) 간격으로 해 주세요"라는 서버의 권고. 300ms = 0.3초.
    poll_interval_ms: int = 300


# 작업 상태 응답의 모양. tasks/get(폴링)과 tasks/cancel(취소)이 모두 이 모양으로 답함.
class TaskStateResult(types.Result):
    """tasks/get · tasks/cancel 응답: 작업의 현재 상태.

    - status == "completed" 이면 result에 원래 tools/call 결과가 들어감
    - status == "failed"    이면 error에 JSON-RPC 에러가 들어감
    """

    # 이쪽은 코어와 같은 "complete". 작업 핸들(task)과 구별됨: "이 요청에 대한 답은 여기서 끝"이라는 뜻.
    result_type: Literal["complete"] = "complete"
    task_id: str
    status: TaskStatus
    status_message: str | None = None
    poll_interval_ms: int = 300
    # completed일 때만 채워짐. 원래 tools/call이 돌려줬을 CallToolResult를 딕셔너리로 담음.
    result: dict[str, Any] | None = None
    # failed일 때만 채워짐. {"code": ..., "message": ...} 형태.
    error: dict[str, Any] | None = None


# tasks/get, tasks/cancel 요청이 함께 쓰는 params(매개변수) 모양: taskId 하나만 들어 있음.
class TaskIdParams(types.RequestParams):
    """tasks/get · tasks/cancel 요청 파라미터. 와이어 키는 taskId."""

    task_id: str


# 요청 메시지 전체의 모양. Request[params 타입, method 이름 타입]에서 method를 "tasks/get" 한 가지로 못 박음.
# 클라이언트가 session.send_request(...)로 보낼 때 이 객체를 건넴.
class GetTaskRequest(types.Request[TaskIdParams, Literal["tasks/get"]]):
    method: Literal["tasks/get"] = "tasks/get"
    params: TaskIdParams


# 취소 요청. 모양은 조회 요청과 같고 method 이름만 다름.
class CancelTaskRequest(types.Request[TaskIdParams, Literal["tasks/cancel"]]):
    method: Literal["tasks/cancel"] = "tasks/cancel"
    params: TaskIdParams
