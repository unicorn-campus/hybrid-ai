"""날씨 서버 연결 테스트 클라이언트 — MCP Python SDK v2 / Streamable HTTP 전송

wttr.in 외부 API를 호출하는 weather_server.py에 HTTP 주소(http://127.0.0.1:8000/mcp)로 연결하여 도구 2종을 실행함.
네트워크가 필요하며, wttr.in이 일시적으로 응답하지 않으면 실패할 수 있음.

[이 파일이 하는 일]
  client.py(계산기 클라이언트)와 같은 구조임. 다른 점은 세 가지임.
    - 연결 대상이 weather_server.py임
    - 리소스와 프롬프트 없이 도구만 호출함
    - 서버를 자식 프로세스로 띄우지 않고, 이미 떠 있는 서버의 HTTP 주소로 접속함 (Streamable HTTP 전송)
  async/await 문법 설명은 client.py의 주석에 자세히 있으므로 여기서는 날씨 서버를 다루는 부분을 중심으로 설명함.

[실행 방법] (인터넷 연결 필요, 모두 hands-on/mcp 폴더에서 실행)
  1) 터미널 A에서 서버를 먼저 켬 : ./.venv/Scripts/python.exe simple/server/weather_server.py
  2) 터미널 B에서 클라이언트 실행 : ./.venv/Scripts/python.exe simple/client/weather_client.py
  (macOS, Linux는 ./.venv/Scripts/python.exe 대신 ./.venv/bin/python)
  서버가 꺼져 있으면 접속하지 못했다는 안내를 출력하고 끝남.

[처리 흐름]
  1) http://127.0.0.1:8000/mcp 에 접속함 (연결할 때 SDK가 server/discover 요청을 POST로 보냄)
  2) tools/list로 도구 2개(get_weather, get_forecast)를 조회함
  3) get_weather('Seoul') 호출 -> 정상 응답 기대
  4) get_forecast('Busan', days=2) 호출 -> 정상 응답 기대
  5) get_forecast('Busan', days=5) 호출 -> 서버가 입력을 거부하므로 is_error=True 응답 기대

[관련 교재 절] 15.MCP.md 2.2.5절(Streamable HTTP), 2.3절(Tools), 2.9절(SDK v1 -> v2 대응표), 3.2절(간단한 MCP 구현)
"""

import asyncio
import sys

# httpx2: SDK가 HTTP 통신에 쓰는 라이브러리. 여기서는 "서버에 접속하지 못함" 오류(ConnectError)를 알아보려고 가져옴.
import httpx2
from mcp import Client
# streamable_http_client: 주어진 URL로 Streamable HTTP 연결을 만들어 주는 함수 (STDIO의 stdio_client에 해당)
from mcp.client.streamable_http import streamable_http_client

# 접속할 서버 주소. weather_server.py의 HOST, PORT, MCP_PATH와 같아야 함.
# STDIO 방식에서는 "서버 파일 경로"를 알아야 했지만, HTTP 방식에서는 "서버 주소"만 알면 됨.
SERVER_URL = "http://127.0.0.1:8000/mcp"


# [도우미 함수] _text: 응답의 콘텐츠 조각 리스트에서 text만 뽑아 한 문자열로 합침.
#   조각에 text가 없으면 조각 자체를 문자열로 바꿔 씀. 이 함수는 client.py의 것과 같음.
def _text(blocks) -> str:
    return " ".join(getattr(item, "text", str(item)) for item in blocks)


# [메인 함수] main: 날씨 서버에 연결해 도구 목록을 보고, 도구를 세 번 호출해 결과를 출력함.
async def main() -> None:
    # `async with`: 블록 시작 때 서버 주소로 접속하고, 블록이 끝나면 연결을 정리함.
    # STDIO 때와 달리 서버 프로세스를 띄우거나 끄지 않음. 서버는 블록이 끝난 뒤에도 계속 떠 있음.
    # 매 요청은 SERVER_URL로 가는 별도의 HTTP POST가 됨 (교재 2.2.5절 요청 규칙 1)
    async with Client(streamable_http_client(SERVER_URL)) as client:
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


# [도우미 함수] _is_connect_error: 오류 안에 "서버에 접속하지 못함"(httpx2.ConnectError)이 들어 있는지 확인함.
#   SDK는 내부에서 여러 작업을 함께 돌리므로, 접속 오류가 ExceptionGroup(오류 묶음)에 싸여 올라올 수 있음.
#   그래서 묶음이면 안쪽 오류들을 하나씩 열어 봄.
def _is_connect_error(exc: BaseException) -> bool:
    if isinstance(exc, httpx2.ConnectError):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_connect_error(inner) for inner in exc.exceptions)
    return False


# 이 파일을 직접 실행할 때만 main()을 수행함. asyncio.run이 비동기 함수 main()을 실행해 줌.
if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # 가장 흔한 실수는 서버를 켜지 않고 클라이언트부터 실행하는 것임. 이 경우에만 알기 쉬운 안내를 보여 줌.
        if not _is_connect_error(exc):
            raise
        print(f"서버({SERVER_URL})에 접속하지 못했습니다.", file=sys.stderr)
        print("다른 터미널에서 weather_server.py를 먼저 실행했는지 확인하세요.", file=sys.stderr)
        sys.exit(1)
