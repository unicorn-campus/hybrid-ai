"""서버 측 Tasks 확장 구현 (io.modelcontextprotocol/tasks)

SDK가 제공하는 확장 프레임워크(mcp.server.extension.Extension) 위에 직접 구현함.

동작:
  1) 클라이언트가 확장을 선언(capabilities.extensions)한 상태에서
     '오래 걸리는 도구'를 호출하면 → intercept_tool_call이 가로채서
     즉시 TaskCreatedResult(resultType="task")를 반환하고 작업을 백그라운드로 돌림.
  2) 클라이언트가 확장을 선언하지 않았으면 가로채지 않고 그대로 동기 실행함
     (스펙: 지원을 선언하지 않은 클라이언트에게 task를 반환하면 안 됨).
  3) tasks/get   → 현재 상태 조회 (폴링)
     tasks/cancel → 협조적 취소 요청

주의: 상태는 프로세스 메모리에 보관함. 실제 운영에서는 재시작·다중 인스턴스를 견디도록
      외부 저장소(Redis, DB 등)에 내구성 있게 저장해야 함.

[이 파일이 하는 일]
  "오래 걸리는 도구"를 호출받았을 때, 끝날 때까지 붙잡고 있지 않고 작업 번호표(taskId)만 먼저 돌려준 뒤
  실제 일은 서버 안에서 따로 계속 돌리는 장치를 만듦. 번호표로 상태를 묻거나(tasks/get) 취소(tasks/cancel)하는
  요청도 이 파일이 받아서 처리함.

[다른 파일과의 관계]
  - common/task_protocol.py : 응답과 요청의 모양(TaskCreatedResult 등)을 가져다 씀
  - server/batch_server.py  : 이 확장을 MCPServer에 등록하고, 오래 걸리는 도구(run_batch)를 넘겨줌

[SDK 확장 틀에서 쓰는 부품]
  Extension.settings()             : "이 확장을 지원함"이라고 알릴 때 같이 보낼 설정값
  Extension.intercept_tool_call()  : tools/call 요청이 진짜 도구에 닿기 전에 끼어들 수 있는 자리
  Extension.methods() + MethodBinding : tasks/get 같은 '새 요청 이름'을 서버에 추가하는 자리

[처리 흐름]
  1) tools/call(run_batch) 도착 → intercept_tool_call 이 먼저 받음
  2) 일반 도구이거나 클라이언트가 확장을 선언하지 않았으면 → call_next 로 넘겨 평소처럼 끝까지 실행
  3) 그 외에는 TaskRecord 를 만들어 보관하고 _run 을 백그라운드로 시작, 곧바로 TaskCreatedResult 반환
  4) _run 이 끝나면 TaskRecord 의 상태가 completed 또는 failed 로 바뀜 (취소되면 cancelled)
  5) 클라이언트의 tasks/get 은 _handle_get 이, tasks/cancel 은 _handle_cancel 이 받아 TaskRecord 를 읽거나 바꿈

[상태 전이]
  working ──(정상 종료)──▶ completed
  working ──(예외 발생)──▶ failed
  working ──(취소 요청)──▶ cancelled      (completed, failed, cancelled 는 종료 상태라 더 바뀌지 않음)

[관련 교재] 15.MCP.md 2.2.4절(확장 협상), 2.6절(확장과 Tasks), 2.9절(SDK v2 변경), 3.5절(Tasks 실습)
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입이 필요한 코드가 있을 때만 그쪽이 나중에 해석함. (힌트에 아직 정의되지 않은 이름이 있어도 오류가 나지 않음)
from __future__ import annotations

# asyncio: 파이썬의 비동기 처리 도구. "기다리는 동안 다른 일을 하게 해 주는" 장치임.
import asyncio
# contextvars: '실행 흐름마다 따로 들고 다니는 변수'를 만드는 도구 (아래 _progress_reporter에서 설명)
import contextvars
import sys
import traceback
import uuid
from collections.abc import Awaitable, Callable, Sequence
# dataclass: 필드 이름만 적으면 __init__ 같은 반복 코드를 자동으로 만들어 주는 데코레이터(@ 붙은 꾸밈 표시)
from dataclasses import dataclass, field
from typing import Any

import mcp_types as types
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError

# 공용 와이어 타입 (batch_server.py가 sys.path에 common/ 폴더를 추가해 두었기 때문에 이 이름으로 가져올 수 있음)
from task_protocol import (
    EXTENSION_ID,
    CancelTaskRequest,  # noqa: F401  (클라이언트와 형태를 맞추기 위해 함께 노출)
    GetTaskRequest,  # noqa: F401
    TaskCreatedResult,
    TaskIdParams,
    TaskStateResult,
    TaskStatus,
)


# 로그를 stderr(표준 오류 출력)로 보냄. 이 서버는 STDIO 전송이라 stdout은 MCP 메시지 전용 통로이므로
# print를 그대로 쓰면 메시지가 깨짐. flush=True는 버퍼에 모으지 말고 바로 내보내라는 뜻.
def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# 진행 상황 보고 통로.
# 도구 함수의 시그니처를 건드리면 입력 스키마가 오염되므로(그리고 SDK는 '_' 로 시작하는
# 파라미터를 거부함) ContextVar로 전달함. 백그라운드 작업 안에서만 값이 설정됨.
#   ContextVar는 "실행 흐름(asyncio 작업)마다 따로 보관되는 사물함"임.
#   흐름 A가 값을 넣어도 흐름 B에서는 보이지 않으므로, 동시에 도는 여러 작업이 서로의 보고를 섞지 않음.
#   같은 흐름 안에서 이어서 부르는 함수들은 모두 같은 사물함 값을 봄.
#   기본값 None: 사물함이 비어 있으면 "진행 보고를 받는 곳이 없음(= 동기 실행)"이라는 뜻임.
_progress_reporter: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar(
    "mcp_task_progress", default=None
)


# 도구 구현부(batch_server.py의 run_batch)가 부르는 보고 함수. 도구는 작업으로 도는지 모르는 채로 호출해도 됨.
def report_progress(message: str) -> None:
    """도구 구현부에서 호출하는 진행 보고 함수.

    작업(task)으로 실행 중이면 상태 메시지를 갱신하고, 동기 실행 중이면 아무 일도 하지 않음.
    """
    reporter = _progress_reporter.get()
    # 보고 받는 곳이 있을 때만 전달함 (동기 실행이면 None이라 그냥 지나감)
    if reporter is not None:
        reporter(message)


# 서버가 작업 1건마다 하나씩 들고 있는 장부. 클라이언트가 tasks/get 으로 묻는 값의 원천임.
# @dataclass 덕분에 TaskRecord(task_id="...")처럼 필드를 바로 채워 만들 수 있음.
@dataclass
class TaskRecord:
    """서버가 보관하는 작업 1건의 상태."""

    # 작업 번호표
    task_id: str
    # 현재 상태. 만들어질 때는 working으로 시작함 (상태 전이의 출발점)
    status: TaskStatus = "working"
    # 사람이 읽는 진행 메시지 ("3/5 처리 중" 등)
    status_message: str | None = None
    # completed일 때 최종 결과(CallToolResult를 딕셔너리로 바꾼 것)가 들어감
    result: dict[str, Any] | None = None
    # failed일 때 오류 정보가 들어감
    error: dict[str, Any] | None = None
    # 백그라운드에서 도는 실제 작업 객체. 취소할 때 이 객체의 cancel()을 부름.
    # field(repr=False): 객체를 print 할 때 이 필드는 보여 주지 않음 (내용이 길고 의미 없어서)
    runner: asyncio.Task[None] | None = field(default=None, repr=False)


# 확장 본체. MCPServer(extensions=[...]) 에 넣으면 서버가 아래 부품들(settings, intercept_tool_call, methods)을 읽어 감.
class TasksExtension(Extension):
    """오래 걸리는 도구 호출을 작업(task)으로 바꿔주는 확장."""

    # 확장의 이름표. 서버 capabilities.extensions 에 이 이름으로 광고됨 (교재 2.2.4절)
    identifier = EXTENSION_ID

    # 입력: long_running = {도구이름: 실제 구현 코루틴}, poll_interval_ms = 폴링 권고 간격, ttl_ms = 기록 보관 시간
    # 인자 목록의 * 뒤 값은 반드시 이름을 붙여(poll_interval_ms=300) 넘겨야 함.
    def __init__(
        self,
        long_running: dict[str, Callable[..., Awaitable[Any]]],
        *,
        poll_interval_ms: int = 300,
        ttl_ms: int = 600_000,
    ) -> None:
        # 어떤 도구를 비동기 작업으로 돌릴지: {도구이름: 실제 구현 코루틴}
        self._long_running = long_running
        self._poll_interval_ms = poll_interval_ms
        self._ttl_ms = ttl_ms
        # 작업 장부 모음: {taskId: TaskRecord}. 서버 메모리에만 있으므로 서버를 다시 켜면 사라짐
        self._tasks: dict[str, TaskRecord] = {}

    # -- 확장 광고 ---------------------------------------------------------
    # 서버가 클라이언트에게 "Tasks 확장을 지원합니다"라고 알릴 때 함께 실어 보낼 설정값을 돌려줌.
    # 와이어: capabilities.extensions["io.modelcontextprotocol/tasks"] = {"pollIntervalMs": 300}
    def settings(self) -> dict[str, Any]:
        """capabilities.extensions["io.modelcontextprotocol/tasks"]에 실릴 설정."""
        return {"pollIntervalMs": self._poll_interval_ms}

    # -- tools/call 가로채기 ------------------------------------------------
    # tools/call 요청마다 진짜 도구보다 먼저 호출됨 (SDK가 확장에 주는 '끼어들기' 자리).
    # 입력: params(도구 이름과 인자), ctx(이 요청의 문맥, 클라이언트 선언 정보 포함),
    #       call_next(내가 끼어들지 않고 원래 처리 흐름을 이어 가고 싶을 때 부르는 함수)
    # 출력: 직접 만든 결과(TaskCreatedResult)를 돌려주거나, call_next 의 결과(일반 도구 결과)를 그대로 돌려줌
    async def intercept_tool_call(
        self,
        params: types.CallToolRequestParams,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        # 호출된 도구가 '오래 걸리는 도구 목록'에 있는지 찾음 (없으면 None)
        impl = self._long_running.get(params.name)
        if impl is None:
            return await call_next(ctx)  # 일반 도구는 그대로 통과

        # 클라이언트가 Tasks 확장을 선언하지 않았으면 작업 핸들을 돌려주면 안 됨(스펙 요구사항).
        #   선언하지 않은 클라이언트는 resultType="task"를 이해하지 못해 '알 수 없는 결과'로 버리기 때문임.
        #   그래서 가로채지 않고 다음 처리기(call_next)에 넘겨 일반 도구처럼 끝까지 실행함 (교재 3.5절).
        #   이 경우 클라이언트는 결과가 나올 때까지 기다린 뒤 완성된 결과를 한 번에 받음.
        if not self._client_declared(ctx):
            # 스펙 요구사항: 확장을 선언하지 않은 클라이언트에게 task를 돌려주면 안 됨.
            _log(f"[tasks] 클라이언트가 확장 미선언 → {params.name} 동기 실행")
            return await call_next(ctx)

        # 번호표 만들기: "task-" + 무작위 문자열 12자리 (uuid4는 겹칠 확률이 사실상 0인 무작위 ID)
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        # 장부 한 줄을 만들어 보관함. 이 시점의 상태는 working (상태 전이의 시작)
        record = TaskRecord(task_id=task_id, status_message="작업을 시작했습니다.")
        self._tasks[task_id] = record

        # 도구에 넘길 인자들을 딕셔너리로 복사함. 인자가 없으면(None) 빈 딕셔너리를 씀
        arguments = dict(params.arguments or {})
        # 응답을 보내기 전에 작업을 '내구성 있게' 만들어야 한다는 것이 스펙 요구사항임.
        # 이 예제는 메모리 딕셔너리에 먼저 등록한 뒤 실행을 시작함.
        #   asyncio.create_task: "이 코루틴을 지금 바로 백그라운드에서 돌리기 시작하라"는 명령임.
        #   기다리지 않고 바로 다음 줄로 넘어가므로, 아래 return 이 곧바로 실행되어 번호표가 먼저 나감.
        #   (작업은 계속 도는 중이고, 그 결과는 _run 이 record 에 기록함)
        record.runner = asyncio.create_task(self._run(record, impl, arguments))
        _log(f"[tasks] {params.name} → 작업 생성 {task_id}")

        # 최종 결과가 아니라 '작업 핸들'을 돌려줌. 와이어에서는 resultType="task", taskId, status="working",
        # ttlMs, pollIntervalMs 로 나감 (snake_case 필드가 camelCase 로 자동 변환됨, 교재 2.2.1절과 3.5절)
        return TaskCreatedResult(
            task_id=task_id,
            status="working",
            status_message=record.status_message,
            ttl_ms=self._ttl_ms,
            poll_interval_ms=self._poll_interval_ms,
        )

    # -- 확장이 추가하는 RPC ------------------------------------------------
    # 서버에 새 요청 이름(tasks/get, tasks/cancel)을 추가함. SDK가 이 목록을 읽어 요청을 알맞은 함수로 연결해 줌.
    #   MethodBinding(요청 이름, 매개변수 모양, 처리 함수) 한 건이 "이 이름이 오면 이 함수로 보내라"는 연결표임.
    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding(method="tasks/get", params_type=TaskIdParams, handler=self._handle_get),
            MethodBinding(method="tasks/cancel", params_type=TaskIdParams, handler=self._handle_cancel),
        )

    # tasks/get 처리: 번호표로 장부를 찾아 현재 상태를 돌려줌 (폴링 한 번에 해당). 장부는 읽기만 하고 바꾸지 않음.
    async def _handle_get(
        self, ctx: ServerRequestContext[Any, Any], params: TaskIdParams
    ) -> HandlerResult:
        record = self._require(params.task_id)
        return self._state(record)

    # tasks/cancel 처리: 아직 끝나지 않은 작업이면 취소로 표시하고 백그라운드 작업에 멈추라고 요청함.
    async def _handle_cancel(
        self, ctx: ServerRequestContext[Any, Any], params: TaskIdParams
    ) -> HandlerResult:
        record = self._require(params.task_id)
        # 취소는 '협조적'임. 서버가 의사를 접수할 뿐 반드시 중단된다는 보장은 없음.
        #   이미 종료 상태(completed, failed, cancelled)면 아무것도 바꾸지 않고 현재 상태를 그대로 알려 줌.
        if record.status not in {"completed", "failed", "cancelled"}:
            if record.runner is not None:
                # asyncio의 cancel()도 "멈춰 주세요"라는 요청일 뿐임. 작업이 다음 await(기다리는 지점)에
                # 이르렀을 때 CancelledError 예외가 던져지면서 멈춤. 계산 중에는 즉시 멈추지 않음.
                record.runner.cancel()
            # 상태 전이: working → cancelled (요청을 접수한 시점에 바로 표시함)
            record.status = "cancelled"
            record.status_message = "클라이언트 요청으로 취소되었습니다."
            _log(f"[tasks] 취소 접수: {record.task_id}")
        return self._state(record)

    # -- 내부 헬퍼 ---------------------------------------------------------
    # 클라이언트가 Tasks 확장을 선언했는지 True/False로 알려 줌.
    def _client_declared(self, ctx: ServerRequestContext[Any, Any]) -> bool:
        """클라이언트가 요청 _meta에서 이 확장을 선언했는지 확인함."""
        # require_client_extension은 미선언 시 -32021 MCPError를 던지므로 감싸서 bool로 변환함.
        #   (-32021은 "필요한 클라이언트 능력이 선언되지 않음"을 뜻하는 오류 코드임)
        from mcp.server.mcpserver import require_client_extension

        # try/except: 예외가 날 수 있는 코드를 시도하고, 예외가 나면 except 쪽으로 가서 처리하는 문법
        try:
            require_client_extension(ctx, EXTENSION_ID)
        except MCPError:
            # 선언하지 않았다는 뜻
            return False
        # 예외 없이 지나왔다면 선언한 것
        return True

    # 번호표로 장부를 찾음. 없으면 INVALID_PARAMS(잘못된 매개변수) 오류를 던져 클라이언트에게 알림.
    def _require(self, task_id: str) -> TaskRecord:
        record = self._tasks.get(task_id)
        if record is None:
            raise MCPError(types.INVALID_PARAMS, f"알 수 없는 taskId: {task_id}")
        return record

    # 장부(TaskRecord)를 와이어로 보낼 응답(TaskStateResult)으로 옮겨 담음.
    # 장부와 응답은 모양이 비슷하지만 별개 객체임: 장부는 서버 내부용, 응답은 클라이언트에게 나가는 용도.
    def _state(self, record: TaskRecord) -> TaskStateResult:
        return TaskStateResult(
            task_id=record.task_id,
            status=record.status,
            status_message=record.status_message,
            poll_interval_ms=self._poll_interval_ms,
            result=record.result,
            error=record.error,
        )

    # 백그라운드에서 도는 본체. create_task 로 시작되어, 도구를 끝까지 실행하고 결과를 장부에 적음.
    # 입력: record(적을 장부), impl(실제 도구 함수), arguments(도구에 넘길 인자)
    # 출력: 없음(None). 결과는 반환하지 않고 record 에 기록함. 이 함수를 직접 기다리는 곳이 없기 때문임.
    async def _run(
        self,
        record: TaskRecord,
        impl: Callable[..., Awaitable[Any]],
        arguments: dict[str, Any],
    ) -> None:
        """백그라운드에서 실제 작업을 수행하고 상태를 갱신함."""

        # 도구 안의 report_progress(...) 가 부르게 될 함수. 받은 메시지를 장부의 상태 메시지에 적음.
        # (함수 안에 함수를 만드는 문법. 바깥 함수의 record 를 안쪽에서 그대로 쓸 수 있음)
        def progress(message: str) -> None:
            record.status_message = message

        # 이 코루틴은 별도 asyncio Task에서 실행되므로 여기서 설정한 ContextVar가
        # 작업 실행 구간에만 적용됨.
        #   즉 이 작업의 사물함에만 progress 함수가 들어가고, 다른 작업이나 동기 실행에는 영향이 없음.
        _progress_reporter.set(progress)

        try:
            # **arguments 는 딕셔너리를 이름 붙은 인자로 풀어 넘기는 문법: {"items": 4}가 items=4가 됨.
            # await: 도구가 끝날 때까지 기다리되, 기다리는 동안 서버는 다른 요청(tasks/get 등)을 처리할 수 있음.
            value = await impl(**arguments)
        except asyncio.CancelledError:
            # 취소 요청(runner.cancel())이 도착했을 때 여기로 옴.
            # 상태 전이: working → cancelled (_handle_cancel 이 이미 적었어도 한 번 더 확실히 적음)
            record.status = "cancelled"
            record.status_message = "작업이 취소되었습니다."
            _log(f"[tasks] 취소 완료: {record.task_id}")
            # 취소 신호는 다시 던져야 asyncio가 "이 작업은 취소로 끝났다"고 올바르게 처리함
            raise
        except Exception as exc:  # noqa: BLE001 - 어떤 예외든 failed로 기록
            # 도구 안에서 예외가 났을 때 여기로 옴. 서버가 죽지 않도록 잡아서 장부에 기록만 함.
            # 상태 전이: working → failed. 클라이언트가 tasks/get 으로 이 오류를 읽어 감.
            record.status = "failed"
            record.status_message = str(exc)
            # JSON-RPC 오류 형식({"code", "message"}). INTERNAL_ERROR는 "서버 내부 오류"를 뜻하는 표준 코드임.
            record.error = {"code": types.INTERNAL_ERROR, "message": str(exc)}
            _log(f"[tasks] 실패: {record.task_id} - {exc}")
            _log(traceback.format_exc())
            return

        # 완료: 원래 tools/call이 돌려줬을 결과를 그대로 담아둠.
        #
        # 주의: 도구에 반환 타입 힌트가 있으면 SDK가 outputSchema를 만들고,
        #       클라이언트는 structuredContent가 없는 결과를 거부함.
        #       따라서 비정형 content와 구조화 출력을 함께 채워야 함.
        #       (SDK는 스칼라 반환값을 {"result": 값} 형태로 감쌈)
        #   스칼라: 문자열이나 숫자처럼 하나의 값. 딕셔너리면 그대로, 아니면 {"result": 값}으로 감쌈.
        structured = value if isinstance(value, dict) else {"result": value}

        # 상태 전이: working → completed (예외 없이 도구가 끝까지 실행됨)
        record.status = "completed"
        record.status_message = "작업이 완료되었습니다."
        # 결과를 CallToolResult(원래 tools/call 응답 모양)로 만든 뒤, 딕셔너리로 바꿔 장부에 보관함.
        #   content: 사람이 읽는 글 형태 결과, structured_content: 프로그램이 읽는 구조화 결과
        #   model_dump(by_alias=True, ...): 필드 이름을 camelCase 와이어 이름(isError 등)으로 바꿔 JSON 호환 값으로 만듦
        #   exclude_none=True: 값이 비어 있는(None) 필드는 아예 빼서 와이어를 깔끔하게 유지함
        record.result = types.CallToolResult(
            content=[types.TextContent(type="text", text=str(value))],
            structured_content=structured,
            is_error=False,
        ).model_dump(by_alias=True, mode="json", exclude_none=True)
        _log(f"[tasks] 완료: {record.task_id}")
