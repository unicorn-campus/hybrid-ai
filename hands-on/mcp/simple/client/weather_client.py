"""날씨 서버 연결 테스트 클라이언트 — MCP Python SDK v2

wttr.in 외부 API를 호출하는 weather_server.py에 연결하여 도구 2종을 실행함.
네트워크가 필요하며, wttr.in이 일시적으로 응답하지 않으면 실패할 수 있음.

[이 파일이 하는 일]
  client.py(계산기 클라이언트)와 같은 구조임. 다른 점은 연결 대상이 weather_server.py이고,
  리소스와 프롬프트 없이 도구만 호출한다는 점임. 연결 방법과 async/await 문법 설명은 client.py의 주석에
  자세히 있으므로 여기서는 날씨 서버를 다루는 부분을 중심으로 설명함.

[실행 방법]
  hands-on/mcp 폴더에서 `python simple/client/weather_client.py` (인터넷 연결 필요).
  서버를 먼저 켤 필요 없음. 클라이언트가 weather_server.py를 자식 프로세스로 실행함.

[처리 흐름]
  1) weather_server.py를 STDIO 서버로 띄워 연결함 (연결할 때 SDK가 server/discover를 수행)
  2) tools/list로 도구 2개(get_weather, get_forecast)를 조회함
  3) get_weather('Seoul') 호출 -> 정상 응답 기대
  4) get_forecast('Busan', days=2) 호출 -> 정상 응답 기대
  5) get_forecast('Busan', days=5) 호출 -> 서버가 입력을 거부하므로 is_error=True 응답 기대

[관련 교재 절] 15.MCP.md 2.2.5절(STDIO), 2.3절(Tools), 2.9절(SDK v1 -> v2 대응표), 3.2절(간단한 MCP 구현)
"""

import asyncio
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters, stdio_client

# 이 파일의 위치(simple/client)에서 한 칸 위(simple)로 올라가 server/weather_server.py를 가리킴.
# 절대경로를 쓰면 어느 폴더에서 실행해도 서버를 찾음 (client.py와 같은 방식).
SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "server" / "weather_server.py"
# 서버가 한글을 주고받을 때 글자가 깨지지 않도록 UTF-8을 쓰라고 자식 프로세스에 전달하는 환경변수임.
SERVER_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


# [도우미 함수] _text: 응답의 콘텐츠 조각 리스트에서 text만 뽑아 한 문자열로 합침.
#   조각에 text가 없으면 조각 자체를 문자열로 바꿔 씀. 이 함수는 client.py의 것과 같음.
def _text(blocks) -> str:
    return " ".join(getattr(item, "text", str(item)) for item in blocks)


# [메인 함수] main: 날씨 서버에 연결해 도구 목록을 보고, 도구를 세 번 호출해 결과를 출력함.
async def main() -> None:
    # 서버를 어떤 명령으로 실행할지 정함: 지금 쓰는 파이썬으로 weather_server.py를 실행함.
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        env=SERVER_ENV,
    )

    # `async with`: 블록 시작 때 서버를 띄워 연결하고, 블록이 끝나면 연결과 서버 프로세스를 정리함.
    async with Client(stdio_client(params)) as client:
        # server/discover로 받아 둔 서버 이름(weather_server.py의 MCPServer("Weather")의 "Weather")을 출력함.
        print(f"서버 연결 완료: {client.server_info.name}")

        # tools/list: 서버가 등록한 도구 이름과 설명(함수의 docstring)을 받아 옴.
        tools = await client.list_tools()
        print("\n=== 도구 목록 ===")
        for tool in tools.tools:
            print(f"  - {tool.name}: {tool.description}")

        # 정상 호출: tools/call {"name": "get_weather", "arguments": {"city": "Seoul"}}
        # 서버가 wttr.in에 물어 현재 날씨 글을 만들어 돌려줌. 성공이면 is_error는 False임.
        print("\n=== get_weather('Seoul') ===")
        result = await client.call_tool("get_weather", {"city": "Seoul"})
        print(f"  is_error: {result.is_error}")
        print(_text(result.content))

        # 인자가 두 개인 호출. days를 생략하면 서버의 기본값 3이 쓰이지만 여기서는 2를 명시함.
        print("\n=== get_forecast('Busan', days=2) ===")
        result = await client.call_tool("get_forecast", {"city": "Busan", "days": 2})
        print(f"  is_error: {result.is_error}")
        print(_text(result.content))

        # 일부러 범위를 벗어난 값(5)을 보내는 실패 시험임. 서버가 days 범위를 검사해 ValueError를 일으키고,
        # SDK가 이를 is_error=True 응답으로 바꿔 돌려줌. 클라이언트는 예외를 받는 것이 아니라
        # is_error가 True인 정상적인 결과 객체를 받음. 메시지 글자는 서버의 원래 문구가 아니라
        # SDK의 고정 문구("Error executing tool get_forecast")가 옴. 자세한 사유는 서버 stderr 로그에 있음.
        # 즉 이 시험은 '실패했는데 프로그램은 죽지 않는' 모습을 보여 주려는 것임 (교재 2.3절 Tools).
        print("\n=== get_forecast('Busan', days=5)  → 검증 실패 기대 ===")
        result = await client.call_tool("get_forecast", {"city": "Busan", "days": 5})
        print(f"  is_error: {result.is_error}")
        print(f"  메시지  : {_text(result.content)}")


# 이 파일을 직접 실행할 때만 main()을 수행함. asyncio.run이 비동기 함수 main()을 실행해 줌.
if __name__ == "__main__":
    asyncio.run(main())
