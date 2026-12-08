"""요청 스코프 알림 실습 — 진행률과 로그는 '구독 스트림'이 아니라 '해당 요청의 응답 스트림'으로 온다

MCP 2026-07-28은 알림을 두 갈래로 명확히 나눔.

  ┌─ 요청 스코프 알림 ─────────────────────────────────────────────┐
  │ notifications/progress, notifications/message                  │
  │ → 그 알림이 관계된 **요청의 응답 스트림**으로만 전달됨          │
  │ → subscriptions/listen 스트림에는 절대 실리지 않음              │
  └────────────────────────────────────────────────────────────────┘
  ┌─ 변경 알림 ────────────────────────────────────────────────────┐
  │ tools/list_changed, resources/updated 등                       │
  │ → subscriptions/listen 응답 스트림으로 전달됨                   │
  └────────────────────────────────────────────────────────────────┘

이 스크립트는 **구독 스트림을 열어 둔 채로** 진행률과 로그를 발생시키는 도구를 호출하여,
구독 스트림에는 아무것도 오지 않는다는 것을 건수로 증명함.

추가로 두 알림 모두 **옵트인**임을 확인함.
  - 진행률: 클라이언트가 progress_callback을 주면 SDK가 progressToken을 실어 보냄
  - 로그  : 클라이언트가 log_level을 지정해야 함
            (스펙: 서버는 logLevel이 없는 요청에 notifications/message를 보내면 안 됨)

[실행 방법] (hands-on/mcp 폴더에서. 서버는 이 클라이언트가 자식 프로세스로 띄움)
  python subscriptions/client/request_scoped_client.py

[처리 흐름] 실험 네 가지(A ~ D)를 차례로 돌려 건수를 비교함
  준비) 모든 변경 종류를 구독하는 감시 태스크를 열어 두고, 구독으로 오는 이벤트 수를 셈
  [A] 진행률 옵트인(progress_callback) + 로그 옵트인(log_level) 상태로 long_task 호출
      → 진행률과 로그는 이 요청의 응답 스트림으로 오고, 구독 스트림에는 0건이어야 함
  [B] progress_callback 없이 같은 도구 호출 → 진행률 0건, 로그는 log_level이 있으므로 계속 옴
  [C] append_note로 실제 변경을 일으킴 → 이번에는 구독 스트림에 1건 이상 와야 함
  [D] log_level을 주지 않은 새 클라이언트로 호출 → 로그 0건이어야 함

관련 교재: 15.MCP.md 2.4.3절(어떤 알림이 어디로 가나), 3.4.2절(요청별 진행률과 로그)
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입이 필요한 코드가 있을 때만 그쪽이 나중에 해석함. (이 파일에는 그런 코드가 없어 실행 결과와 상관없음)
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# mcp_types: MCP 메시지의 타입 정의 모음. 여기서는 로그 알림의 모양(LoggingMessageNotificationParams)을 가져옴.
import mcp_types as types
from mcp import Client, StdioServerParameters, stdio_client

SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "server" / "watch_server.py"
SERVER_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


# 결과 블록 목록에서 글자만 뽑아 이어 붙이는 도우미
def _text(blocks) -> str:
    return "".join(getattr(b, "text", str(b)) for b in blocks)


# 서버를 자식 프로세스로 띄우는 전송 계층을 만드는 도우미. [D]에서 새 클라이언트를 만들 때도 재사용하려고 분리함.
def _transport():
    return stdio_client(
        StdioServerParameters(
            command=sys.executable,
            args=[str(SERVER_SCRIPT)],
            env=SERVER_ENV,
        )
    )


# 경로별로 알림이 몇 건 왔는지 세는 계수기 (진행률, 로그, 구독 이벤트 세 가지 칸)
class Counters:
    """각 경로로 몇 건이 들어왔는지 세는 계수기."""

    def __init__(self) -> None:
        self.subscription_events = 0  # 구독 스트림(subscriptions/listen)으로 온 변경 알림 수
        self.progress = 0  # 요청 응답 스트림으로 온 진행률 알림 수
        self.logs = 0  # 요청 응답 스트림으로 온 로그 알림 수


# 구독 하나를 열어 두고 변경 알림이 올 때마다 건수만 세는 감시 태스크.
# 이 구독의 목적은 '진행률과 로그가 여기로 안 온다'를 보이는 것임 (오면 카운터가 올라가서 들킴).
async def watch_everything(client: Client, counters: Counters, stop: asyncio.Event) -> None:
    """모든 변경 종류를 구독해 두고 들어오는 건수를 셈.

    진행률·로그가 여기로 오지 않는다는 것을 보이기 위해 필터를 최대한 넓게 엶.
    """
    # 필터를 넓게: 도구, 프롬프트, 리소스 목록 변경 전부 + 두 리소스의 내용 변경까지 구독함.
    # 이렇게 해도 진행률과 로그는 오지 않아야 '종류가 달라서'가 아니라 '경로가 달라서'임이 분명해짐.
    async with client.listen(
        tools_list_changed=True,
        prompts_list_changed=True,
        resources_list_changed=True,
        resource_subscriptions=["watch://notes", "watch://status"],
    ) as sub:
        print(f"[구독] 열림. 서버가 수락한 필터: {sub.honored}")

        # 구독 이벤트를 계속 받아 세는 안쪽 함수(중첩 함수). 아래에서 백그라운드 태스크로 돌림.
        async def pump() -> None:
            # async for: 알림이 올 때마다 한 건씩 받는 반복문 (올 때까지 기다림)
            async for event in sub:
                counters.subscription_events += 1
                print(f"[구독] 이벤트 수신 #{counters.subscription_events}: {type(event).__name__}")

        # create_task: pump를 백그라운드로 시작시킴. 이 함수 본문은 기다리지 않고 바로 다음 줄로 감.
        task = asyncio.create_task(pump())
        # stop 깃발이 올라올 때까지 여기서 기다림. main이 모든 실험을 마치면 stop.set()을 호출함.
        await stop.wait()
        task.cancel()  # 실험이 끝났으므로 받기 작업을 중단함
        print("[구독] 종료")


# 프로그램의 본체. 실험 [A] ~ [C]는 같은 클라이언트로 돌리고, [D]는 아래 main_without_log_level이 따로 돌림.
async def main() -> None:
    counters = Counters()

    # 로그 알림이 올 때 SDK가 불러 주는 콜백 (요청 응답 스트림으로 온 notifications/message 한 건마다 실행됨)
    async def on_log(params: types.LoggingMessageNotificationParams) -> None:
        counters.logs += 1
        print(f"    [로그  ] level={params.level} data={params.data}")

    # 진행률 알림이 올 때 SDK가 불러 주는 콜백 (notifications/progress 한 건마다 실행됨)
    # 인자: 현재 진행값, 전체 값(없을 수 있음), 서버가 붙인 메시지(없을 수 있음)
    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        counters.progress += 1
        print(f"    [진행률] {progress}/{total} - {message}")

    async with Client(
        _transport(),
        # 로그 옵트인: 요청 _meta에 io.modelcontextprotocol/logLevel 이 실려 나감
        # (서버는 이 값이 있는 요청에만 로그 알림을 보냄. logging_callback은 받은 로그를 처리할 함수임)
        log_level="info",
        logging_callback=on_log,
    ) as client:
        print(f"서버 연결 완료: {client.server_info.name} / protocol={client.protocol_version}\n")

        # 감시용 구독을 백그라운드 태스크로 열어 둠 (stop 깃발이 올라가면 끝남)
        stop = asyncio.Event()
        watcher = asyncio.create_task(watch_everything(client, counters, stop))
        await asyncio.sleep(0.5)  # ack 대기 (구독이 완전히 열린 뒤에 실험을 시작하려고 잠깐 기다림)

        # ------------------------------------------------------------------
        print("\n" + "=" * 72)
        print("[A] 진행률·로그 옵트인 상태로 long_task 호출")
        print("     → 구독 스트림에는 오지 않고, 이 요청의 응답 스트림으로 전달되어야 함")
        print("=" * 72)
        # 호출 전 구독 이벤트 수를 기억해 두었다가, 호출 후 늘었는지(= 구독으로 샜는지) 비교함
        before = counters.subscription_events
        result = await client.call_tool(
            "long_task", {"steps": 4, "delay": 0.25},
            progress_callback=on_progress,      # progressToken 옵트인
            # progress_callback을 주면 SDK가 요청에 progressToken을 실어 보내고, 서버는 그 토큰이 있을 때만
            # notifications/progress를 이 요청의 응답 스트림으로 보냄 (교재 2.4.3절).
        )
        await asyncio.sleep(0.3)  # 마지막 알림이 처리될 시간을 줌
        print(f"  결과: {_text(result.content)}")
        print(f"  → 진행률 수신 {counters.progress}건, 로그 수신 {counters.logs}건")
        print(f"  → 구독 스트림 수신 {counters.subscription_events - before}건  (0이어야 정상)")

        # ------------------------------------------------------------------
        print("\n" + "=" * 72)
        print("[B] 진행률 옵트인 없이 같은 도구 호출 (progress_callback 미지정)")
        print("     → progressToken이 없으므로 진행률 알림이 오지 않아야 함")
        print("=" * 72)
        # 이전 건수를 기억해 두고 이번 호출에서 늘어난 만큼만 계산함
        p_before, l_before = counters.progress, counters.logs
        await client.call_tool("long_task", {"steps": 3, "delay": 0.2})
        await asyncio.sleep(0.3)
        print(f"  → 진행률 수신 {counters.progress - p_before}건  (0이어야 정상)")
        print(f"  → 로그 수신 {counters.logs - l_before}건  (log_level은 여전히 유효하므로 >0)")

        # ------------------------------------------------------------------
        print("\n" + "=" * 72)
        print("[C] 실제 '변경'을 일으킴 (append_note)")
        print("     → 이번에는 구독 스트림이 반응해야 함")
        print("=" * 72)
        # 대조 실험: 진짜 변경 알림은 구독 스트림으로 온다는 것을 보여 줘서 [A]의 0건이 우연이 아님을 증명함
        before = counters.subscription_events
        await client.call_tool("append_note", {"text": "요청 스코프 알림 실습"})
        await asyncio.sleep(0.5)
        print(f"  → 구독 스트림 수신 {counters.subscription_events - before}건  (1 이상이어야 정상)")

        # 실험이 끝났으니 감시 구독을 멈추게 하고, 태스크가 정리될 때까지 기다림
        stop.set()
        await watcher

    # ----------------------------------------------------------------------
    print("\n" + "=" * 72)
    print("최종 집계")
    print("=" * 72)
    print(f"  진행률 알림(요청 응답 스트림) : {counters.progress}건")
    print(f"  로그 알림(요청 응답 스트림)   : {counters.logs}건")
    print(f"  구독 스트림 이벤트            : {counters.subscription_events}건")
    print("\n결론: 진행률·로그는 구독 스트림이 아니라 '그 요청의 응답 스트림'으로만 전달됨.")


# [D] 실험. log_level을 주지 않은 별도 클라이언트로 같은 도구를 호출해 로그가 0건인지 확인함.
async def main_without_log_level() -> None:
    """[D] log_level을 지정하지 않으면 로그 알림 자체가 오지 않음을 확인."""
    print("\n" + "=" * 72)
    print("[D] log_level 미지정 클라이언트로 long_task 호출")
    print("     → 서버는 logLevel 없는 요청에 notifications/message를 보내면 안 됨(스펙)")
    print("=" * 72)
    # 로그 건수를 딕셔너리에 담는 이유: 안쪽 함수 on_log가 바깥 변수의 '내용'을 바꾸게 하는 간단한 방법임
    logs = {"n": 0}

    async def on_log(params: types.LoggingMessageNotificationParams) -> None:
        logs["n"] += 1

    # logging_callback은 등록하되 log_level은 주지 않음
    # → '받을 준비(콜백)'는 있지만 '보내 달라는 요청(logLevel)'이 없으므로 서버가 보내지 않아야 함
    async with Client(_transport(), logging_callback=on_log) as client:
        await client.call_tool("long_task", {"steps": 2, "delay": 0.2})
        await asyncio.sleep(0.3)
    print(f"  → 로그 수신 {logs['n']}건  (0이어야 정상)")


# 직접 실행했을 때만 시작함. [A] ~ [C]를 먼저, 이어서 [D]를 순서대로 돌림.
if __name__ == "__main__":

    # 두 async 함수를 차례로 부르는 작은 진입 함수. asyncio.run은 async 함수를 실제로 돌려 주는 시작 스위치임.
    async def run() -> None:
        await main()
        await main_without_log_level()

    asyncio.run(run())
