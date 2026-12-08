"""Tasks 확장 클라이언트 — 완료 / 실패 / 취소 3가지 상태를 모두 확인함

시나리오
  1) 완료 : run_batch(items=4) → taskId 발급 → tasks/get 폴링 → completed
  2) 실패 : run_batch(items=4, fail_at=2) → failed + 에러 메시지
  3) 취소 : 작업 핸들만 받아두고 tasks/cancel 호출 → cancelled
  4) 대조 : 확장을 선언하지 않은 클라이언트는 같은 도구가 '동기'로 실행됨

[이 파일이 하는 일]
  Tasks 확장의 효과를 눈으로 확인하는 실행용 프로그램임. 서버(batch_server.py)를 자식 프로세스로 띄우고,
  같은 도구 run_batch 를 네 가지 방식으로 호출해서 결과가 어떻게 다른지 화면에 출력함.
  서버를 따로 켜지 않아도 이 파일 하나만 실행하면 됨.

[다른 파일과의 관계]
  - client/tasks_client_extension.py : 시나리오 1 ~ 3 에서 붙이는 클라이언트 확장 (자동 폴링, get_task, cancel_task)
  - common/task_protocol.py          : 시나리오 3 에서 응답 타입을 확인할 때 TaskCreatedResult 를 사용
  - server/batch_server.py           : 시나리오마다 자식 프로세스로 새로 띄우는 서버

[처리 흐름]
  1) main 이 시나리오 4개를 차례로 실행함 (각 시나리오는 서버를 새로 띄우고, 끝나면 연결과 서버를 정리함)
  2) 시나리오 1(완료)과 2(실패): 확장을 붙인 Client 로 call_tool 을 한 번만 부르면, 확장이 알아서
     taskId 를 받고 폴링하여 최종 결과를 돌려줌
  3) 시나리오 3(취소): 자동 폴링을 끄고 번호표를 직접 받아 get_task 와 cancel_task 를 손으로 호출함
  4) 시나리오 4(대조): 확장을 붙이지 않은 Client 로 같은 도구를 호출 → 서버가 번호표 대신 완성된 결과를 줌

[관련 교재] 15.MCP.md 2.6절(확장과 Tasks), 3.5절(Tasks 실습)
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입이 필요한 코드가 있을 때만 그쪽이 나중에 해석함. (이 파일에는 그런 코드가 없어 실행 결과와 상관없음)
from __future__ import annotations

# asyncio: 비동기 프로그램(async/await)을 실행하고 기다리는 데 쓰는 파이썬 표준 도구
import asyncio
import sys
from pathlib import Path

# common/ 의 공용 와이어 타입을 임포트하기 위한 경로 추가
#   파이썬은 sys.path 목록의 폴더에서 모듈을 찾으므로, 이 파일 기준으로 계산한 폴더를 목록 맨 앞에 넣음.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "common"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# Client: MCP 서버에 연결해 도구를 부르는 SDK의 고수준 클라이언트.
# StdioServerParameters: 서버를 어떤 명령으로 띄울지 적은 설정. stdio_client: 그 설정으로 서버를 띄우고 통신 통로를 만듦.
# (# noqa: E402 는 import 가 맨 위가 아니어도 경고하지 말라는 점검 도구용 표시. sys.path 수정이 먼저여야 해서 필요함)
from mcp import Client, StdioServerParameters, stdio_client  # noqa: E402

from task_protocol import TaskCreatedResult  # noqa: E402
from tasks_client_extension import (  # noqa: E402
    TasksClientExtension,
    cancel_task,
    get_task,
)

# 띄울 서버 파일의 위치 (client/ 의 옆 폴더 server/ 안의 batch_server.py)
SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "server" / "batch_server.py"
# 서버 프로세스에 넘길 환경 변수. 한글 출력이 윈도우에서 깨지지 않도록 UTF-8 을 강제함
SERVER_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


# 도구 결과의 content(글 조각 목록)를 하나의 문자열로 이음. 글 조각이 아니면 str() 로 문자열 변환함.
# getattr(b, "text", 기본값): b 에 text 속성이 있으면 그 값을, 없으면 기본값을 돌려주는 함수
def _text(blocks) -> str:
    return "".join(getattr(b, "text", str(b)) for b in blocks)


def _transport():
    """서버를 자식 프로세스로 띄우는 STDIO 전송을 만듦.

    Client에 StdioServerParameters를 그대로 넘기면 안 되고,
    반드시 stdio_client(...)로 감싼 전송 객체를 넘겨야 함.
    (문자열을 넘기면 Streamable HTTP URL로 해석됨)
    """
    # sys.executable: 지금 이 프로그램을 돌리는 파이썬 실행 파일 경로. 같은 가상환경의 파이썬으로 서버를 띄우려는 것임.
    return stdio_client(
        StdioServerParameters(
            command=sys.executable,
            args=[str(SERVER_SCRIPT)],
            env=SERVER_ENV,
        )
    )


# 시나리오 1: 정상 완료. 호출 코드는 평범한 도구 호출 한 줄인데, 안에서는 작업 번호표와 폴링이 자동으로 일어남.
async def scenario_completed() -> None:
    print("\n" + "=" * 70)
    print("[시나리오 1] 완료 — taskId 발급 → tasks/get 폴링 → completed")
    print("=" * 70)
    # async with: 연결을 열고, 블록이 끝나면(오류가 나도) 연결 정리를 자동으로 하는 문법.
    #   extensions=[TasksClientExtension()] 가 "Tasks 확장을 지원함" 선언이자 resultType="task" 자동 처리 장치임 (교재 2.2.4절)
    async with Client(_transport(), extensions=[TasksClientExtension()]) as client:
        # 4개 항목, 항목당 0.3초 → 약 1.2초 걸리는 작업. 서버는 곧바로 taskId 를 주고, 확장이 폴링하며 기다림.
        # 확장이 working 상태를 여러 번 보다가 completed 를 만나면 최종 결과를 이 변수에 담아 줌.
        result = await client.call_tool("run_batch", {"items": 4, "delay": 0.3})
        print(f"  최종 is_error: {result.is_error}")
        print(f"  최종 결과   : {_text(result.content)}")


# 시나리오 2: 실패. 서버 작업이 중간에 예외를 던지면 상태가 failed 가 되고, 클라이언트는 오류 결과를 받음.
async def scenario_failed() -> None:
    print("\n" + "=" * 70)
    print("[시나리오 2] 실패 — 2번째 항목에서 예외 → failed")
    print("=" * 70)
    async with Client(_transport(), extensions=[TasksClientExtension()]) as client:
        # fail_at=2: 서버의 run_batch 가 2번째 항목에서 일부러 예외를 냄 → 서버에서 working → failed
        # 확장이 failed 를 만나면 is_error=True 인 결과("[작업 실패] ...")로 바꿔 줌 (예외로 던지지 않고 결과로 돌려줌)
        result = await client.call_tool(
            "run_batch", {"items": 4, "delay": 0.2, "fail_at": 2}
        )
        print(f"  최종 is_error: {result.is_error}")
        print(f"  최종 결과   : {_text(result.content)}")


# 시나리오 3: 취소. 자동 폴링에 맡기지 않고, 번호표를 직접 받아 상태 조회와 취소를 손으로 보냄.
async def scenario_cancelled() -> None:
    print("\n" + "=" * 70)
    print("[시나리오 3] 취소 — 작업 핸들만 받고 tasks/cancel 호출")
    print("=" * 70)
    # 확장을 등록하되 자동 폴링을 피하기 위해 저수준 session.call_tool(allow_claimed=True)를 사용함.
    # allow_claimed=True를 주면 SDK가 resolve()를 돌리지 않고 원본 결과를 그대로 넘겨줌.
    #   claimed(가로챈 결과): 확장이 "내가 처리하겠다"고 선언한 resultType 의 응답. 여기서는 resultType="task" 응답임.
    #   저수준 session.call_tool 은 기본값(False)이면 이런 응답에 UnexpectedClaimedResult 예외를 냄(SDK 소스 확인).
    #   True 로 하면 번호표(TaskCreatedResult)를 그대로 돌려받아 호출부가 직접 다룰 수 있음.
    async with Client(_transport(), extensions=[TasksClientExtension()]) as client:
        # 10개 항목, 항목당 0.4초 → 완료까지 약 4초 걸리는 작업. 번호표만 받고 곧바로 돌아옴
        created = await client.session.call_tool(
            "run_batch", {"items": 10, "delay": 0.4}, allow_claimed=True
        )
        # 받은 것이 번호표 모양이 맞는지 확인. 아니면 AssertionError 로 중단하고 실제 타입을 알려 줌
        assert isinstance(created, TaskCreatedResult), type(created)
        print(f"  작업 핸들: taskId={created.task_id} status={created.status}")

        # 작업이 어느 정도 진행되도록 0.9초 기다린 뒤 손으로 한 번 조회함 (수동 폴링)
        await asyncio.sleep(0.9)
        state = await get_task(client.session, created.task_id)
        print(f"  폴링 1회 : status={state.status} ({state.status_message})")

        # 취소 요청. 서버가 "접수"했다는 뜻이고, 반드시 멈춘다는 보장은 아님 (협조적 취소, 교재 2.6절).
        # 서버에서 working → cancelled 로 상태가 바뀌고 서버의 백그라운드 작업에 멈추라는 신호가 감.
        cancelled = await cancel_task(client.session, created.task_id)
        print(f"  취소 요청 : status={cancelled.status} ({cancelled.status_message})")

        # 잠시 뒤 다시 조회해서 취소 상태가 유지되는지 확인함 (접수 직후 값만 믿지 않고 한 번 더 확인)
        await asyncio.sleep(0.5)
        final = await get_task(client.session, created.task_id)
        print(f"  최종 상태 : status={final.status}")


# 시나리오 4: 대조군. 확장을 선언하지 않은 클라이언트는 같은 도구를 평범한 동기 호출처럼 받음.
async def scenario_no_extension() -> None:
    print("\n" + "=" * 70)
    print("[시나리오 4] 대조 — 확장을 선언하지 않으면 같은 도구가 동기 실행됨")
    print("=" * 70)
    # extensions 를 넘기지 않았으므로 capabilities 에 Tasks 확장이 실리지 않음
    # → 서버의 intercept_tool_call 이 "미선언"으로 판단해 task 를 돌려주지 않고 도구를 끝까지 실행함 (스펙 요구사항)
    async with Client(_transport()) as client:  # extensions 미지정
        tools = await client.list_tools()
        print(f"  도구 목록: {[t.name for t in tools.tools]}")
        print("  run_batch 동기 호출 (완료까지 블로킹)...")
        # 3개 × 0.2초 = 약 0.6초 동안 이 줄에서 결과를 기다림. 번호표도 폴링도 없이 완성된 결과를 한 번에 받음
        result = await client.call_tool("run_batch", {"items": 3, "delay": 0.2})
        print(f"  결과: {_text(result.content)}")


# 프로그램 전체 흐름: 네 시나리오를 순서대로 실행함. 앞 시나리오가 끝나야 다음이 시작됨(await).
async def main() -> None:
    await scenario_completed()
    await scenario_failed()
    await scenario_cancelled()
    await scenario_no_extension()
    print("\n모든 시나리오 완료")


# 이 파일을 직접 실행했을 때만 main 을 돌림. asyncio.run 이 비동기 함수 main 을 실행하고 끝날 때까지 기다림.
if __name__ == "__main__":
    asyncio.run(main())
