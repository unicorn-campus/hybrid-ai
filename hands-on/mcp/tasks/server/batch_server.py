"""배치 작업 MCP 서버 — Tasks 확장 실습

오래 걸리는 배치 작업을 동기로 붙잡고 있지 않고 **작업 핸들(taskId)** 로 돌려준 뒤,
클라이언트가 tasks/get으로 폴링하여 결과를 받아가는 흐름을 보여줌.

도구:
  - run_batch(items, delay, fail_at) : 오래 걸리는 배치. Tasks 확장이 가로채 작업으로 실행함
  - ping()                           : 일반(즉시 응답) 도구. 가로채지 않음

STDIO 전송이므로 stdout 출력 금지. 로그는 stderr로만 남김.

[이 파일이 하는 일]
  학습용 MCP 서버 한 대를 만듦. 도구는 두 개이고, 하나(run_batch)는 일부러 느리게 만들어서
  Tasks 확장의 효과를 눈으로 볼 수 있게 함. 서버를 만들 때 TasksExtension 을 끼워 넣는 것이 핵심임.

[다른 파일과의 관계]
  - server/tasks_extension.py : 이 서버에 끼워 넣는 Tasks 확장 (작업 번호표 발급, 조회, 취소를 담당)
  - common/task_protocol.py   : tasks_extension 이 간접적으로 사용하는 공용 타입
  - client/client.py          : 이 파일을 자식 프로세스로 실행해서 호출하는 쪽 (서버를 따로 켤 필요 없음)

[처리 흐름]
  1) 모듈을 불러올 때 common/, server/ 폴더를 import 경로에 추가함
  2) MCPServer 를 만들면서 TasksExtension({"run_batch": run_batch}) 를 등록함
  3) 같은 run_batch 를 일반 도구로도 등록하고 ping 도구도 등록함
  4) 직접 실행되면 STDIO 로 클라이언트의 요청을 기다림
     - 확장을 선언한 클라이언트가 run_batch 호출 → 확장이 가로채 작업 번호표를 먼저 응답
     - 확장을 선언하지 않은 클라이언트가 호출 → 가로채지 않으므로 run_batch 가 끝날 때까지 실행되고 결과를 응답

[관련 교재] 15.MCP.md 2.6절(확장과 Tasks), 3.5절(Tasks 실습)
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입은 필요한 쪽(여기서는 MCP SDK가 도구 입력 형식을 만들 때)이 나중에 해석함.
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# common/ 디렉터리의 공용 와이어 타입을 임포트하기 위한 경로 추가
#   파이썬은 sys.path 목록에 있는 폴더에서 모듈을 찾음. 이 파일 위치를 기준으로 폴더를 계산해 목록 맨 앞에 넣음.
#   Path(__file__).resolve(): 이 파일의 절대 경로, .parent: 한 칸 위 폴더. parent.parent 는 tasks/ 폴더가 됨.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "common"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# MCPServer: SDK가 제공하는 고수준 서버 클래스. 도구 등록과 요청 처리를 맡아 줌.
# (아래 # noqa: E402 는 "import 가 파일 맨 위가 아니어도 경고하지 마라"는 코드 점검 도구용 표시임.
#  위에서 sys.path 를 먼저 고쳐야 하므로 순서를 바꿀 수 없음)
from mcp.server.mcpserver import MCPServer  # noqa: E402
from tasks_extension import TasksExtension, report_progress  # noqa: E402


# stderr 로그 함수. STDIO 전송에서는 stdout 이 MCP 메시지 전용이라 사람이 읽을 로그는 stderr 로 보냄.
def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# 오래 걸리는 배치 도구 본체. 이 함수가 곧 MCP 도구 run_batch 가 됨.
# 입력: items(처리할 항목 수), delay(항목 하나당 걸리는 시간, 초), fail_at(몇 번째에서 일부러 실패시킬지, 없으면 None)
# 출력: 완료 문장 하나(str). 중간에 예외가 나면 문자열 대신 예외가 전파됨.
# async def: 비동기 함수. 안에서 await 로 기다리는 동안 서버가 다른 요청을 처리할 수 있음.
#
# 진행 상황("3/5 처리 중")을 알리는 방법: 매개변수로 받지 않고 report_progress()를 부름.
#   - 보고용 함수를 매개변수(progress=...)로 받으면 SDK가 그 칸까지 도구 입력 목록(스키마)에 올림.
#     그러면 LLM이 채울 수도 없고 채워서도 안 되는 칸이 섞임.
#   - 이름을 _progress처럼 '_'로 시작하게 해서 숨기려 해도, SDK가 그런 매개변수는 아예 받지 않음.
#   - 그래서 Tasks 확장이 작업을 시작할 때 '그 작업 전용 사물함'(ContextVar)에 보고용 함수를 넣어 둠.
#     report_progress()는 그 사물함을 열어 보고함. 작업마다 사물함이 따로라 동시에 돌아도 보고가 섞이지 않음.
#   - 확장을 거치지 않고 평범한 도구로 바로 실행되면 사물함이 비어 있어 report_progress()는 아무 일도 하지 않음.
# 이 설명을 아래 docstring이 아니라 여기 주석에 두는 이유: docstring은 LLM에게 보내는 도구 설명이 되므로
#   도구를 쓰는 데 필요한 내용만 남김.
async def run_batch(items: int = 5, delay: float = 0.4, fail_at: int | None = None) -> str:
    """items개 항목을 처리하는 배치 작업. 항목당 delay초가 걸림.

    fail_at을 지정하면 그 번째 항목에서 실패함(실패 상태 확인용).
    """
    # 지금까지 처리 끝낸 항목 수
    processed = 0
    # 1번부터 items번까지 한 건씩 처리하는 반복문. range(1, items + 1)은 1, 2, ..., items 를 차례로 돌려줌
    for i in range(1, items + 1):
        # "일하는 척" 하는 줄. sleep 은 기다리는 동안 다른 요청 처리를 허용하는 await 이므로,
        # 이 사이에 클라이언트의 tasks/get(상태 조회)과 tasks/cancel(취소)이 끼어들 수 있음.
        # 취소 요청도 이런 await 지점에서만 효과가 나타남 (협조적 취소).
        await asyncio.sleep(delay)
        # 실패 시나리오용: fail_at 번째 항목에 도달하면 일부러 예외를 던짐.
        # 작업으로 실행 중이면 확장(_run)이 이 예외를 잡아 상태를 failed 로 바꿈 (working → failed).
        if fail_at is not None and i == fail_at:
            raise RuntimeError(f"{i}번째 항목 처리 중 오류 발생")
        processed += 1
        # 진행 상황을 알림. 작업으로 실행 중이면 "3/5 처리 중" 같은 메시지가 tasks/get 응답의 statusMessage 로 보임
        report_progress(f"{processed}/{items} 처리 중")
        _log(f"[batch] {processed}/{items} 처리")
    # 여기까지 오면 모든 항목이 성공한 것. 이 값이 확장에 의해 completed 상태의 result 가 됨
    return f"배치 완료: {processed}건 처리"


# 서버 객체 만들기. "BatchServer"는 서버 이름이고, instructions 는 클라이언트(와 모델)에게 보여 줄 서버 소개글임.
mcp = MCPServer(
    "BatchServer",
    instructions="오래 걸리는 배치 작업을 Tasks 확장으로 비동기 실행하는 학습용 서버",
    # 확장 등록: run_batch 도구 호출을 가로채 작업으로 실행함
    #   딕셔너리 {"run_batch": run_batch}: "run_batch 라는 이름의 도구 호출은 작업으로 돌려라"는 목록.
    #   poll_interval_ms=300: 클라이언트에게 "0.3초 간격으로 물어보세요"라고 권고함.
    #   이 등록이 있으면 서버가 capabilities.extensions 에 Tasks 확장을 광고하고 tasks/get, tasks/cancel 도 받게 됨.
    extensions=[TasksExtension({"run_batch": run_batch}, poll_interval_ms=300)],
)

# run_batch를 '도구'로도 등록함 → tools/list에 스키마가 노출되고,
# 확장을 선언하지 않은 클라이언트에게는 이 함수가 그대로 동기 실행됨.
#   (확장은 "가로챌 도구 목록"만 알 뿐이고, 도구를 클라이언트에게 알리고 실제 실행 통로를 만드는 것은 이 등록임)
#   스키마: 도구가 받는 인자의 이름과 타입을 설명한 명세. 함수 시그니처(items: int 등)에서 자동으로 만들어짐.
# 주의(기존 주석 정정): 이 함수에는 _progress 같은 파라미터가 없고, 진행 보고는 ContextVar 로 하므로
# 입력 스키마에는 items, delay, fail_at 세 개만 들어감.
mcp.add_tool(run_batch, name="run_batch")


# 일반 도구 예시. 즉시 끝나므로 확장이 가로채지 않고, 항상 평범한 결과("pong")를 돌려줌.
# 확장이 도구 이름 목록(long_running)에 있는 것만 가로챈다는 점을 대조해서 보여 주는 용도임.
# @mcp.tool(): 아래 함수를 MCP 도구로 등록하는 데코레이터(함수 위에 붙이는 꾸밈 표시)
@mcp.tool()
def ping() -> str:
    """즉시 응답하는 일반 도구 (가로채지 않음)."""
    return "pong"


# 이 파일을 직접 실행했을 때만 서버를 띄움 (다른 파일이 import 만 할 때는 실행되지 않음).
# STDIO 전송: 표준 입력으로 요청을 받고 표준 출력으로 응답을 보냄. 클라이언트가 이 프로세스를 직접 띄워서 연결함.
if __name__ == "__main__":
    mcp.run(transport="stdio")
