"""변경 알림 구독 MCP 서버 — subscriptions/listen 실습

MCP 2026-07-28은 서버→클라이언트 변경 알림 경로를 하나로 통합했음.
  - 제거: HTTP GET 스트림, resources/subscribe / resources/unsubscribe RPC
  - 신설: subscriptions/listen  — 클라이언트가 '받고 싶은 알림 종류'를 지정해 여는 롱리브 스트림

이 서버는 두 종류의 변경을 만들어 냄.
  1) 리소스 변경 : 메모 파일에 내용을 덧붙이고 notifications/resources/updated 발송
  2) 도구 목록 변경 : 런타임에 도구를 등록/삭제하고 notifications/tools/list_changed 발송

클라이언트는 이 둘을 **서로 다른 구독**으로 열고 subscriptionId로 구분해 처리함.

STDIO 전송이므로 stdout 출력 금지. 로그는 stderr로만 남김.

[실행 방법]
  이 서버는 직접 실행하지 않음. 클라이언트가 자식 프로세스로 띄워 줌. (hands-on/mcp 폴더에서)
    python subscriptions/client/client.py                  (변경 알림 구독 실습)
    python subscriptions/client/request_scoped_client.py   (진행률과 로그 실습)

[이 서버가 가진 것]
  리소스 2개  : watch://notes(메모 내용), watch://status(메모 줄 수)
  도구 4개    : append_note, add_greeting_tool, remove_greeting_tool, long_task

[처리 흐름]
  1) 클라이언트가 subscriptions/listen으로 '받고 싶은 알림 종류'를 담아 스트림을 엶
  2) 서버는 첫 메시지로 notifications/subscriptions/acknowledged를 보내 '실제로 수락한 필터'를 알려 줌
  3) 도구가 호출되어 ctx.notify_resource_updated / ctx.notify_tools_changed가 실행되면
     SDK가 그 필터와 맞는 구독 스트림에만 알림을 내보냄 (모든 알림에 subscriptionId가 붙음)
  4) long_task의 진행률과 로그는 구독 스트림이 아니라 '그 도구 호출의 응답 스트림'으로 나감

관련 교재: 15.MCP.md 2.4.3절(subscriptions/listen), 3.4절(MCP 서버 알림 실습)
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입은 필요한 쪽(여기서는 MCP SDK가 도구 입력 형식을 만들 때)이 나중에 해석함.
from __future__ import annotations

import asyncio
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

from mcp import MCPDeprecationWarning
from mcp.server.mcpserver import Context, MCPServer

# Logging 기능(ctx.info/ctx.log)은 2026-07-28에서 폐기 예정(SEP-2577)이라
# 호출할 때마다 MCPDeprecationWarning이 발생함.
# 이 예제는 "로그 알림이 어느 스트림으로 가는가"를 보여주기 위해 의도적으로 사용하므로
# 출력이 지저분해지지 않도록 경고만 끔. 신규 구현은 stderr 또는 OpenTelemetry를 쓸 것.
# (warnings.simplefilter("ignore", 종류): 그 종류의 경고를 화면에 띄우지 않게 하는 파이썬 기능)
warnings.simplefilter("ignore", MCPDeprecationWarning)

# 메모 파일 위치. 이 파일 옆의 data 폴더 안 notes.txt를 씀 (__file__ = 지금 이 파일).
DATA_DIR = Path(__file__).resolve().parent / "data"
NOTES_FILE = DATA_DIR / "notes.txt"

# 리소스 URI. MCP에서 리소스는 'watch://notes' 같은 주소로 구분함. 구독도 이 주소 단위로 함.
NOTES_URI = "watch://notes"
STATUS_URI = "watch://status"


# 로그는 stderr로만 보냄. stdout은 JSON-RPC 메시지 전용이라 print를 그냥 쓰면 통신이 깨짐 (교재 2.2.5절).
def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# 서버 본체. 첫 인자는 서버 이름, instructions는 클라이언트에게 알려 주는 서버 소개문임.
mcp = MCPServer(
    "WatchServer",
    instructions="메모 파일과 도구 목록의 변경을 알림으로 알려주는 학습용 서버",
)


# 메모 폴더와 파일이 없으면 만들어 두는 도우미. 리소스나 도구가 실행될 때마다 먼저 부르는 안전장치임.
def _ensure_files() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)  # exist_ok=True: 이미 있어도 오류를 내지 않음
    if not NOTES_FILE.exists():
        NOTES_FILE.write_text("(메모 없음)\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Resources — 클라이언트가 변경 알림을 구독할 대상
# ---------------------------------------------------------------------------
# @mcp.resource(주소): 아래 함수를 '읽기 전용 자료'로 등록하는 장식자(데코레이터).
#   클라이언트가 resources/read로 이 주소를 읽으면 함수의 반환값이 내용으로 돌아감.
# 구독은 '이 주소가 바뀌면 알려 줘'라는 신청이고, 알림 자체에는 새 내용이 없음. 내용은 다시 읽어야 함.
@mcp.resource(NOTES_URI)
def read_notes() -> str:
    """메모 파일의 현재 내용을 반환함."""
    _ensure_files()
    return NOTES_FILE.read_text(encoding="utf-8")


# 구독 대상이 아닌 리소스 (클라이언트 예제에서 'notes만 구독하면 status 변경은 안 온다'를 비교하려는 용도)
@mcp.resource(STATUS_URI)
def read_status() -> str:
    """메모 개수 등 상태 요약을 반환함 (구독하지 않은 리소스와 비교용)."""
    _ensure_files()
    # 빈 줄을 뺀 나머지 줄만 셈 (ln.strip()이 빈 문자열이면 거짓이 되어 걸러짐)
    lines = [ln for ln in NOTES_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return f"메모 {len(lines)}줄"


# ---------------------------------------------------------------------------
# Tools — 변경을 일으키고 알림을 발송함
# ---------------------------------------------------------------------------
# 도구 1: 메모를 한 줄 덧붙이고, '리소스가 바뀌었다'는 알림을 보냄.
# 파이썬 문법: `async def`는 기다리는 동안 다른 일을 할 수 있는 함수, `await`는 그 결과를 기다리는 표시임.
#   ctx(Context)는 SDK가 이 요청의 정보를 담아 넣어 주는 객체로, 알림 보내기 같은 기능이 여기에 들어 있음.
@mcp.tool()
async def append_note(text: str, ctx: Context) -> str:
    """메모 파일에 한 줄을 덧붙이고 리소스 변경 알림을 발송함."""
    _ensure_files()
    stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")  # 시:분:초 도장을 찍어 줄 앞에 붙임
    # "a" = append 모드. 기존 내용 뒤에 이어 씀. with 블록이 끝나면 파일이 자동으로 닫힘.
    with NOTES_FILE.open("a", encoding="utf-8") as f:
        f.write(f"[{stamp}] {text}\n")

    # 이 호출이 notifications/resources/updated 를 발생시킴.
    # 해당 URI를 resource_subscriptions에 넣어 구독한 클라이언트에게만 전달됨.
    # (와이어에서는 {"method": "notifications/resources/updated", "params": {"uri": "watch://notes",
    #  "_meta": {"io.modelcontextprotocol/subscriptionId": <listen 요청의 id>}}} 가 구독 스트림으로 나감)
    # URI는 글자가 정확히 같아야 맞는 것으로 처리됨 (SDK 설명: exact string match).
    await ctx.notify_resource_updated(NOTES_URI)
    _log(f"[watch] 메모 추가 + resources/updated 발송: {text}")
    return f"메모를 추가했습니다: {text}"


# 도구 2: 서버가 돌아가는 도중에 새 도구를 하나 만들어 등록하고, '도구 목록이 바뀌었다'는 알림을 보냄.
@mcp.tool()
async def add_greeting_tool(name: str, ctx: Context) -> str:
    """런타임에 인사 도구를 추가하고 도구 목록 변경 알림을 발송함."""
    tool_name = f"greet_{name}"

    # 함수 안에 함수를 정의함(중첩 함수). name은 바깥 함수의 값을 그대로 가져다 씀.
    def _greet() -> str:
        return f"안녕하세요, {name}님!"

    # 도구 이름과 설명은 함수의 __name__과 __doc__에서 읽으므로, 등록 전에 이 값을 새로 지정해 줌.
    _greet.__name__ = tool_name
    _greet.__doc__ = f"{name}님에게 인사함 (런타임 등록 도구)."
    mcp.add_tool(_greet, name=tool_name)

    # 이 호출이 notifications/tools/list_changed 를 발생시킴.
    # tools_list_changed=True로 구독한 클라이언트에게만 전달됨.
    # 알림에는 '무엇이 어떻게 바뀌었는지'가 없고 '바뀌었다'는 신호뿐임 → 받은 쪽이 list_tools로 다시 읽어야 함.
    await ctx.notify_tools_changed()
    _log(f"[watch] 도구 추가 + tools/list_changed 발송: {tool_name}")
    return f"도구를 추가했습니다: {tool_name}"


# 도구 3: add_greeting_tool로 만든 도구를 지우고, 같은 알림을 보냄.
@mcp.tool()
async def remove_greeting_tool(name: str, ctx: Context) -> str:
    """런타임에 추가한 인사 도구를 제거하고 도구 목록 변경 알림을 발송함."""
    tool_name = f"greet_{name}"
    mcp.remove_tool(tool_name)
    await ctx.notify_tools_changed()
    _log(f"[watch] 도구 제거 + tools/list_changed 발송: {tool_name}")
    return f"도구를 제거했습니다: {tool_name}"


# ---------------------------------------------------------------------------
# 요청 스코프 알림(진행률과 로그)을 발생시키는 도구
# ---------------------------------------------------------------------------
# 스펙: notifications/progress 와 notifications/message 는 '구독 스트림'이 아니라
#       **그 알림이 관계된 요청의 응답 스트림**으로만 전달됨.
#       subscriptions/listen 스트림에는 절대 실리지 않음.
#
# 쉬운 설명: 변경 알림은 '구독 신청자 전체에게 오는 안내 방송'이고,
#   진행률과 로그는 '내가 건 이 전화 한 통 안에서만 들리는 중간 보고'임.
#   (비유의 한계: 방송과 전화는 서로 다른 선이지만, STDIO에서는 실제로 한 파이프를 같이 쓰고
#    subscriptionId나 요청 id 같은 꼬리표로 구분함)
# 파라미터 기본값: steps=4(4단계), delay=0.3(단계마다 0.3초 대기).
#   ctx는 타입이 Context인 특별한 자리라 SDK가 요청마다 Context 객체를 채워 넣어 줌.
#   그래서 도구 입력 스키마에는 steps와 delay만 보이고 ctx는 나타나지 않음 (= None은 형식상 기본값임).
@mcp.tool()
async def long_task(steps: int = 4, delay: float = 0.3, ctx: Context = None) -> str:  # type: ignore[assignment]
    """steps단계로 진행되는 작업. 단계마다 진행률과 로그를 보고함.

    - ctx.report_progress() → notifications/progress
      클라이언트가 progressToken을 넣어 옵트인한 경우에만 전달됨.
    - ctx.info() → notifications/message
      요청 _meta에 logLevel이 있는 경우에만 전달됨(스펙: 없으면 서버가 보내면 안 됨).
    둘 다 이 tools/call 요청의 응답 스트림으로만 흐름.
    """
    for i in range(1, steps + 1):
        # asyncio.sleep: 일하는 척 잠시 기다림. await이므로 기다리는 동안 서버가 다른 요청도 받을 수 있음.
        await asyncio.sleep(delay)
        # 진행률 보고(i / steps 와 메시지). 클라이언트가 progress_callback을 줬을 때만 실제로 전송됨.
        # (진행률 옵트인이 없으면 클라이언트에는 진행률이 오지 않음. request_scoped_client.py의 [B]에서 확인함)
        await ctx.report_progress(i, steps, f"{i}/{steps} 단계 완료")
        # 로그 보고. 인자로 딕셔너리를 그대로 줘도 됨. 클라이언트가 log_level을 지정했을 때만 전송됨.
        await ctx.info({"message": "단계 처리", "step": i, "of": steps})
        _log(f"[watch] long_task {i}/{steps} (progress + log 발송)")
    return f"작업 완료: {steps}단계"


# 직접 실행했을 때만 서버를 시작함. 시작 전에 메모 파일을 초기 상태로 되돌려 매번 같은 결과가 나오게 함.
if __name__ == "__main__":
    # 실습 재현성을 위해 서버 기동 시 메모 파일을 초기화함.
    # (클라이언트가 서버를 자식 프로세스로 띄우므로 실행할 때마다 깨끗한 상태에서 시작)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    NOTES_FILE.write_text("(메모 없음)\n", encoding="utf-8")
    mcp.run(transport="stdio")
