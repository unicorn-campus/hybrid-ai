"""변경 알림 구독 클라이언트 — subscriptions/listen 실습

두 개의 구독을 **동시에** 열고, 각 구독이 자기가 요청한 알림만 받는 것을 확인함.

  구독 A : resource_subscriptions=["watch://notes"]  → 메모 파일 변경만 수신
  구독 B : tools_list_changed=True                   → 도구 목록 변경만 수신

STDIO는 모든 메시지가 한 채널을 공유하므로, 스펙상 서버는 모든 알림에
_meta.io.modelcontextprotocol/subscriptionId 를 붙이고 클라이언트는 그것으로 demux 함.
SDK의 listen()이 이 demux를 대신 수행하므로, 사용자는 구독별 async for 루프만 작성하면 됨.

[실행 방법] (hands-on/mcp 폴더에서. 서버는 이 클라이언트가 자식 프로세스로 띄움)
  python subscriptions/client/client.py

[처리 흐름]
  1) 서버(watch_server.py)에 연결함
  2) 구독 A(메모 변경)와 구독 B(도구 목록 변경)를 각각 별도 태스크로 동시에 엶
       와이어: subscriptions/listen 요청이 2개 나가고, 요청 id가 곧 각 구독의 subscriptionId가 됨
       서버는 구독마다 첫 메시지로 notifications/subscriptions/acknowledged를 보냄 (수락한 필터 포함)
  3) trigger_changes가 변경 4건(메모 추가 2, 도구 추가 1, 도구 제거 1)을 순서대로 일으킴
  4) 서버가 알림을 구독 스트림으로 내보내고, SDK가 subscriptionId를 보고 맞는 구독(A 또는 B)에 전달함
  5) 각 구독은 알림을 받을 때마다 '바뀐 내용을 다시 읽고', 기대 건수(2건)를 채우면 루프를 끝냄

관련 교재: 15.MCP.md 2.4.3절(subscriptions/listen), 3.4.1절(변경 알림 구독)
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입이 필요한 코드가 있을 때만 그쪽이 나중에 해석함. (이 파일에는 그런 코드가 없어 실행 결과와 상관없음)
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters, stdio_client
# SubscriptionLost: 서버가 정상적으로 닫지 않았는데 스트림이 끊겼을 때 SDK가 던지는 예외
from mcp.client.subscriptions import SubscriptionLost

# 서버 파일 위치를 이 파일 기준으로 계산함 (parent.parent = subscriptions 폴더)
SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "server" / "watch_server.py"
# 자식 프로세스(서버)가 한글을 UTF-8로 출력하도록 환경 변수를 줌
SERVER_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

# 각 구독이 몇 건을 받으면 루프를 끝낼지 (자동 테스트가 끝나도록 하기 위함)
# 실제 서비스의 구독은 보통 끝나지 않고 계속 열어 둠. 여기서만 실습이 끝나도록 건수로 끊는 것임.
EXPECT_RESOURCE_EVENTS = 2
EXPECT_TOOLS_EVENTS = 2


# 도구나 리소스 결과의 블록 목록에서 글자만 뽑아 이어 붙이는 도우미 (text 속성이 없으면 문자열로 바꿔 씀)
def _text(blocks) -> str:
    return "".join(getattr(b, "text", str(b)) for b in blocks)


# 구독 A. 메모 리소스(watch://notes)가 바뀔 때만 알림을 받아, 바뀐 내용을 다시 읽어 출력함.
# 입력: client(연결된 클라이언트), done(끝났음을 알리는 신호 객체) / 출력: 없음
async def watch_resource(client: Client, done: asyncio.Event) -> None:
    """구독 A: 메모 리소스 변경만 수신함."""
    # 파이썬 문법: `async with ... as sub` 는 '들어갈 때 구독을 열고, 블록을 벗어나면 자동으로 닫는' 구문.
    #   client.listen(...)에 받고 싶은 알림 종류(필터)를 적으면 subscriptions/listen 요청이 나감.
    #   resource_subscriptions: 지정한 주소의 notifications/resources/updated만 받음.
    async with client.listen(resource_subscriptions=["watch://notes"]) as sub:
        # 컨텍스트 진입 = 서버의 ack 수신 완료. honored는 서버가 실제로 수락한 필터임.
        # honored는 '내가 요청한 것 중 서버가 지원하겠다고 한 부분'임. 요청한 것과 다르면 지원 안 되는 항목이 있다는 뜻.
        print(f"[구독 A] 열림. 서버가 수락한 필터: {sub.honored}")
        received = 0
        try:
            # 파이썬 문법: `async for` 는 '결과가 올 때마다 하나씩 받는 반복문'. 알림이 올 때까지 기다리다가
            #   하나 오면 한 바퀴 돌고, 다시 기다림. 서버가 정상적으로 스트림을 닫으면 반복이 끝남.
            async for event in sub:
                received += 1
                print(f"[구독 A] 이벤트 #{received}: {type(event).__name__} {event}")
                # 알림은 '변경되었다'는 신호일 뿐이므로 실제 내용은 다시 읽어야 함(재조회).
                content = await client.read_resource("watch://notes")
                print(f"[구독 A] 재조회 결과:\n{_text(content.contents).rstrip()}")
                if received >= EXPECT_RESOURCE_EVENTS:
                    break
        except SubscriptionLost:
            # 서버가 '정상 종료' 응답 없이 연결이 끊긴 경우. 끊긴 동안의 알림은 다시 보내 주지 않으므로
            # (재전송 없음) 새로 구독하고 최신 상태를 한 번 읽어 맞춰야 함. 이 예제는 안내만 출력함.
            print("[구독 A] 스트림이 정상 종료 없이 끊김 → 재구독 후 재조회 필요")
        finally:
            # 정상이든 오류든 마지막에 항상 실행됨. 메인 쪽에 '이 구독은 끝났다'고 신호를 보냄.
            done.set()
            print("[구독 A] 종료")


# 구독 B. 도구 목록이 바뀔 때만 알림을 받음. 구조는 구독 A와 같고 필터와 재조회 대상만 다름.
async def watch_tools(client: Client, done: asyncio.Event) -> None:
    """구독 B: 도구 목록 변경만 수신함."""
    # tools_list_changed=True: notifications/tools/list_changed만 받음 (메모 변경 알림은 오지 않음)
    async with client.listen(tools_list_changed=True) as sub:
        print(f"[구독 B] 열림. 서버가 수락한 필터: {sub.honored}")
        received = 0
        try:
            async for event in sub:
                received += 1
                print(f"[구독 B] 이벤트 #{received}: {type(event).__name__} {event}")
                # 도구 목록이 바뀌었다는 신호만 왔으므로 list_tools로 최신 목록을 다시 받아 봄
                tools = await client.list_tools()
                names = [t.name for t in tools.tools]
                print(f"[구독 B] 재조회 결과: {names}")
                if received >= EXPECT_TOOLS_EVENTS:
                    break
        except SubscriptionLost:
            print("[구독 B] 스트림이 정상 종료 없이 끊김 → 재구독 후 재조회 필요")
        finally:
            done.set()
            print("[구독 B] 종료")


# 구독이 열려 있는 동안 서버에 변경을 일으키는 도구를 순서대로 호출함 (알림 발생기 역할).
# 변경 1, 3은 메모 → 구독 A만 반응, 변경 2, 4는 도구 목록 → 구독 B만 반응해야 함.
async def trigger_changes(client: Client) -> None:
    """구독이 열린 뒤 변경을 순서대로 일으킴."""
    await asyncio.sleep(0.5)  # 두 구독의 ack가 끝나기를 잠깐 기다림 (열리기 전에 변경하면 알림을 놓침)

    print("\n--- 변경 1: 메모 추가 (구독 A만 반응해야 함) ---")
    await client.call_tool("append_note", {"text": "MCP 2026-07-28 학습 시작"})
    await asyncio.sleep(0.3)  # 알림이 도착해 출력될 시간을 조금 줌

    print("\n--- 변경 2: 도구 추가 (구독 B만 반응해야 함) ---")
    await client.call_tool("add_greeting_tool", {"name": "hong"})
    await asyncio.sleep(0.3)

    print("\n--- 변경 3: 메모 추가 (구독 A만 반응해야 함) ---")
    await client.call_tool("append_note", {"text": "subscriptions/listen 확인 완료"})
    await asyncio.sleep(0.3)

    print("\n--- 변경 4: 도구 제거 (구독 B만 반응해야 함) ---")
    await client.call_tool("remove_greeting_tool", {"name": "hong"})
    await asyncio.sleep(0.3)


# 프로그램의 본체: 연결 → 구독 2개 시작 → 변경 일으키기 → 두 구독이 끝나기를 기다림 → 최종 도구 목록 출력
async def main() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        env=SERVER_ENV,
    )

    # 연결을 열고, 블록이 끝나면 자동으로 닫음 (서버 자식 프로세스도 함께 정리됨).
    # 이 예제는 알림만 받으므로 elicitation 같은 콜백은 필요 없음.
    async with Client(stdio_client(params)) as client:
        print(f"서버 연결 완료: {client.server_info.name} / protocol={client.protocol_version}")

        # asyncio.Event: 'done' 깃발. 구독 코루틴이 끝날 때 set()으로 올림 (이 예제에서는 올리기만 하고 기다리지 않음).
        done_a = asyncio.Event()
        done_b = asyncio.Event()

        # asyncio.create_task: 함수를 '백그라운드 태스크'로 시작시킴. 호출한 쪽은 기다리지 않고 바로 다음 줄로 감.
        #   그래서 구독 A와 B가 동시에 열려 각자 알림을 기다릴 수 있음.
        task_a = asyncio.create_task(watch_resource(client, done_a))
        task_b = asyncio.create_task(watch_tools(client, done_b))

        # 메인은 그 사이에 변경을 일으킴. 같은 연결(client) 하나로 도구 호출과 구독 두 개가 함께 돌아감.
        await trigger_changes(client)

        # 두 구독이 기대 건수를 모두 받을 때까지 잠시 대기 (테스트가 매달리지 않게 타임아웃)
        # asyncio.gather: 여러 태스크가 모두 끝나기를 기다림. wait_for(..., timeout=10): 10초 넘으면 TimeoutError.
        try:
            await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=10)
        except asyncio.TimeoutError:
            print("\n[경고] 기대한 알림을 모두 받지 못하고 타임아웃됨")
            task_a.cancel()
            task_b.cancel()

        print("\n=== 최종 도구 목록 ===")
        tools = await client.list_tools()
        print(f"  {[t.name for t in tools.tools]}")


# 이 파일을 직접 실행했을 때만 시작함. asyncio.run은 async 함수 main을 실제로 돌려 주는 시작 스위치임.
if __name__ == "__main__":
    asyncio.run(main())
