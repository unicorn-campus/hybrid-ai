"""클라이언트 측 Tasks 확장 구현 (io.modelcontextprotocol/tasks)

SDK의 mcp.client.extension.ClientExtension / ResultClaim 위에 직접 구현함.

ResultClaim은 "이 resultType을 내가 처리하겠다"는 선언임.
서버가 tools/call에 resultType="task"를 돌려주면 SDK가 resolve()를 호출하고,
resolve()는 tasks/get으로 종료 상태까지 폴링한 뒤 **평범한 CallToolResult**를 반환함.
덕분에 호출부는 await client.call_tool(...) 한 줄 그대로 유지됨.

[이 파일이 하는 일]
  서버가 보낸 "작업 번호표(resultType="task")"를 받아서, 일이 끝날 때까지 주기적으로 상태를 물어보고
  (폴링), 끝나면 평범한 도구 결과로 바꿔 돌려주는 클라이언트용 확장을 만듦.
  또 클라이언트가 "나는 Tasks 확장을 지원함"이라고 서버에 알리는 역할(능력 선언)도 함께 함.
  이 확장이 없으면 클라이언트는 resultType="task" 응답을 처리할 방법이 없음.

[다른 파일과의 관계]
  - common/task_protocol.py : 응답과 요청의 모양, 종료 상태 목록을 가져다 씀
  - client/client.py        : Client(extensions=[TasksClientExtension()]) 로 이 확장을 붙여 사용함
  - 상대 서버는 server/tasks_extension.py : 이 파일이 보내는 tasks/get, tasks/cancel 을 받아 처리함

[처리 흐름]
  1) Client 가 연결될 때 settings() 값이 capabilities.extensions 에 실려 서버에 "지원함"으로 알려짐 (확장 선언)
  2) 호출부가 call_tool 을 부르면 서버가 resultType="task" 응답(작업 번호표)을 돌려줌
  3) SDK 가 claims() 에 등록된 ResultClaim 으로 이 응답을 알아보고 _resolve 를 호출함
  4) _resolve 가 pollIntervalMs 간격으로 tasks/get 을 보내 종료 상태(completed, failed, cancelled)를 기다림
  5) 종료 상태가 되면 _to_call_tool_result 로 평범한 CallToolResult 로 바꿔 call_tool 의 반환값으로 돌려줌

[관련 교재] 15.MCP.md 2.2.1절(resultType), 2.2.4절(확장 협상), 2.6절(확장과 Tasks), 3.5절(Tasks 실습)
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입이 필요한 코드가 있을 때만 그쪽이 나중에 해석함. (이 파일에는 그런 코드가 없어 실행 결과와 상관없음)
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import mcp_types as types
# ClientExtension: 클라이언트 확장의 부모 클래스. ResultClaim: "이 resultType 은 내가 처리"라는 선언 객체.
# ClaimContext: 처리할 때 SDK가 건네주는 문맥(여기서는 서버와 통신하는 session 을 꺼내 씀).
from mcp.client.extension import ClaimContext, ClientExtension, ResultClaim

# 공용 와이어 타입 (client.py가 sys.path에 common/ 폴더를 추가해 두었기 때문에 이 이름으로 가져올 수 있음)
from task_protocol import (
    EXTENSION_ID,
    TASK_RESULT_TYPE,
    TERMINAL_STATUSES,
    CancelTaskRequest,
    GetTaskRequest,
    TaskCreatedResult,
    TaskIdParams,
    TaskStateResult,
)


# 서버에 tasks/get 을 한 번 보내 작업의 현재 상태를 받아옴.
# 입력: session(서버와 연결된 통신 객체), task_id(조회할 작업 번호표)
# 출력: TaskStateResult (status, statusMessage, 완료 시 result 등)
# 쓰이는 곳: _resolve 의 자동 폴링 반복문, 그리고 client.py 의 취소 시나리오(손으로 한 번씩 조회)
async def get_task(session: Any, task_id: str) -> TaskStateResult:
    """tasks/get 한 번 호출 (수동 폴링용)."""
    # send_request(요청 객체, 응답을 읽을 모양): 요청을 보내고 응답을 TaskStateResult 로 해석해 돌려줌.
    # 와이어: -> {"method":"tasks/get","params":{"taskId":"..."}}  <- {"resultType":"complete","status":...}
    return await session.send_request(
        GetTaskRequest(params=TaskIdParams(task_id=task_id)),
        TaskStateResult,
    )


# 서버에 tasks/cancel 을 보내 취소를 요청함. 입력과 출력은 get_task 와 같음.
# 돌려받는 상태는 "요청을 접수한 시점"의 모습일 뿐이고, 작업이 실제로 멈췄는지는 이후 tasks/get 으로 다시 확인해야 함.
async def cancel_task(session: Any, task_id: str) -> TaskStateResult:
    """tasks/cancel 호출 (협조적 취소 요청)."""
    # 와이어: -> {"method":"tasks/cancel","params":{"taskId":"..."}}  <- {"status":"cancelled",...}
    return await session.send_request(
        CancelTaskRequest(params=TaskIdParams(task_id=task_id)),
        TaskStateResult,
    )


# 종료 상태의 작업을 호출부가 기대하는 평범한 도구 결과(CallToolResult)로 바꿈.
# 입력: 종료 상태가 된 TaskStateResult. 출력: CallToolResult (completed 면 서버가 보관한 원래 결과를 그대로 복원)
# 이 변환 덕분에 호출부는 "작업이었는지"를 몰라도 결과를 읽을 수 있음.
def _to_call_tool_result(state: TaskStateResult) -> types.CallToolResult:
    """종료 상태의 작업을 평범한 CallToolResult로 변환함."""
    # completed: 서버가 result 에 넣어 둔 딕셔너리를 CallToolResult 로 되살림 (원래 tools/call 결과와 같은 모양)
    if state.status == "completed" and state.result is not None:
        return types.CallToolResult.model_validate(state.result)

    # 그 밖의 경우(failed, cancelled, 예상 밖 상태)는 사람이 읽는 글 한 줄로 만들어 알려 줌
    if state.status == "failed":
        # 오류 메시지 우선순위: error.message → 상태 메시지 → 기본 문구. `A or B or C`는 처음으로 값이 있는 쪽을 씀
        message = (state.error or {}).get("message") or state.status_message or "작업 실패"
        text = f"[작업 실패] {message}"
    elif state.status == "cancelled":
        text = f"[작업 취소] {state.status_message or ''}".rstrip()
    else:
        text = f"[작업 상태 {state.status}] {state.status_message or ''}".rstrip()

    # is_error: 실패와 예상 밖 상태는 오류(True), 취소는 오류가 아닌 정상적인 결말(False)로 표시함
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        is_error=state.status != "cancelled",
    )


# 확장 본체. Client(extensions=[TasksClientExtension()]) 에 넣으면 SDK가 settings(), claims()를 읽어 감.
class TasksClientExtension(ClientExtension):
    """resultType="task"를 받아 종료 상태까지 폴링하는 클라이언트 확장."""

    # 확장의 이름표. 서버가 이 값을 보고 "이 클라이언트는 Tasks 확장을 선언했다"고 판단함 (교재 2.2.4절)
    identifier = EXTENSION_ID

    # 입력: verbose(진행 출력 여부), max_polls(폴링 최대 횟수. 끝없이 기다리지 않게 하는 안전 상한)
    def __init__(self, *, verbose: bool = True, max_polls: int = 200) -> None:
        self._verbose = verbose
        self._max_polls = max_polls

    # 클라이언트가 연결 때 서버에 알릴 이 확장의 설정값. 빈 딕셔너리여도 "지원함"이라는 선언 자체는 전달됨.
    # 와이어: capabilities.extensions["io.modelcontextprotocol/tasks"] = {}
    def settings(self) -> dict[str, Any]:
        """capabilities.extensions에 실릴 클라이언트 설정 (빈 객체 = 설정 없이 지원)."""
        return {}

    # "이 resultType 은 내가 처리하겠다"는 선언 목록. SDK가 응답을 받을 때 이 목록과 맞춰 봄.
    #   result_type="task"  : 이 꼬리표가 붙은 응답을 가로채겠다
    #   model=TaskCreatedResult : 응답 JSON 을 이 모양으로 읽겠다
    #   resolve=self._resolve   : 읽은 뒤에 이 함수에게 넘겨 최종 결과를 만들겠다
    def claims(self) -> Sequence[ResultClaim[Any]]:
        return (
            ResultClaim(
                result_type=TASK_RESULT_TYPE,
                model=TaskCreatedResult,
                resolve=self._resolve,
            ),
        )

    # 작업 번호표를 받아 최종 도구 결과로 바꿔 주는 함수. 호출은 SDK가 하며, 우리가 직접 부르지 않음.
    # 입력: created(서버가 준 번호표), ctx(SDK가 건네는 문맥. ctx.session 으로 서버와 통신 가능)
    # 출력: 평범한 CallToolResult. 이 반환값이 호출부 `await client.call_tool(...)` 의 결과가 됨.
    async def _resolve(
        self, created: TaskCreatedResult, ctx: ClaimContext
    ) -> types.CallToolResult:
        """작업 핸들을 받아 tasks/get으로 폴링하고 최종 결과를 반환함."""
        # 서버가 권고한 간격(밀리초)을 초로 바꿈. max(..., 50)은 너무 짧게(50ms 미만) 조르지 않게 하는 하한선.
        interval = max(created.poll_interval_ms, 50) / 1000
        if self._verbose:
            print(
                f"  [tasks] 작업 핸들 수신: taskId={created.task_id} "
                f"status={created.status} pollInterval={created.poll_interval_ms}ms"
            )

        # 폴링 반복문: 최대 max_polls 번까지 "기다림 → 상태 조회 → 끝났는지 확인"을 되풀이함.
        # 서버가 알려 준 pollIntervalMs 간격을 지키는 것이 요점임 (너무 자주 물으면 서버에 부담).
        for attempt in range(1, self._max_polls + 1):
            # 한 번 쉬고 물어봄. await sleep 동안 프로그램 전체가 멈추지 않고 다른 일을 할 수 있음
            await asyncio.sleep(interval)
            state = await get_task(ctx.session, created.task_id)
            if self._verbose:
                print(f"  [tasks] 폴링 #{attempt}: status={state.status} ({state.status_message})")
            # 종료 상태(completed, failed, cancelled)면 더 물을 필요가 없으므로 결과를 만들어 반환하고 끝냄
            if state.status in TERMINAL_STATUSES:
                return _to_call_tool_result(state)

        # 상한 횟수까지 물었는데도 안 끝났을 때: 무한 대기를 막기 위해 시간 초과 오류 결과를 돌려줌.
        # (서버의 작업 자체는 계속 돌고 있을 수 있음. 이 코드는 취소 요청을 보내지 않음)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text="[작업 시간초과] 폴링 상한 초과")],
            is_error=True,
        )
