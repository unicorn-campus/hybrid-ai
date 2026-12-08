"""날씨 조회 MCP 서버 (MCP Python SDK v2 / MCPServer + Streamable HTTP 전송)

외부 API 연동 도구를 보여주는 예제임.
  - 외부 API : wttr.in (무료, API 키 불필요)
               https://wttr.in/{도시}?format=j1  ->  JSON 형식 현재 날씨 + 3일 예보

도구 2종:
  - get_weather(city)        : 도시의 현재 날씨 조회
  - get_forecast(city, days) : 도시의 일별 예보 조회 (최대 3일)

[이 파일이 하는 일]
  calc_server.py가 "서버 안에서 계산하는" 예제였다면, 이 파일은 "바깥 인터넷 서비스(wttr.in)에 물어보고
  그 답을 정리해 돌려주는" 예제임. MCP 서버가 외부 세계와 AI 앱 사이의 다리 역할을 하는 전형적인 모습임.
  이 서버에는 도구만 있고 리소스와 프롬프트는 없음.

[실행 방법]
  HTTP 서버이므로 클라이언트보다 먼저, 별도 터미널에서 직접 실행함. (hands-on/mcp 폴더에서)
    Windows      : ./.venv/Scripts/python.exe simple/server/weather_server.py
    macOS, Linux : ./.venv/bin/python simple/server/weather_server.py
  실행하면 http://127.0.0.1:8000/mcp 주소에서 요청을 기다리며 멈춰 있음. 정상임. 끌 때는 Ctrl+C를 누름.
  그다음 다른 터미널에서 simple/client/weather_client.py를 실행함. 인터넷 연결이 필요함.

[STDIO 방식과 달라진 점]
  - STDIO : 클라이언트가 서버를 자식 프로세스로 띄우고, 표준 입력과 표준 출력으로 메시지를 주고받음
  - HTTP  : 서버가 혼자 떠서 주소(http://127.0.0.1:8000/mcp)를 열어 두고, 클라이언트가 그 주소로 POST 요청을 보냄
  비유하면 STDIO는 "옆자리 동료에게 쪽지 건네기", HTTP는 "가게 주소로 주문 넣기"임.
  가게(서버)가 열려 있으면 여러 손님(클라이언트)이 어디서든 주문할 수 있음 (교재 2.2.5절 Streamable HTTP)

[처리 흐름] (도구 호출 한 번 기준)
  1) 클라이언트가 http://127.0.0.1:8000/mcp 로 HTTP POST를 보냄.
     본문은 tools/call {"name": "get_weather", "arguments": {"city": "Seoul"}}임
  2) 도구 함수가 _fetch_wttr()를 불러 wttr.in에 HTTP GET 요청을 보내고 JSON 답을 받음
  3) 받은 JSON에서 필요한 값(상태, 기온, 습도 등)만 골라 사람이 읽는 문장으로 만듦
  4) 그 문장을 SDK가 {"resultType": "complete", "content": [{"type": "text", ...}]} 모양으로 감싸
     HTTP 응답(JSON 또는 SSE 스트림)으로 돌려줌
  5) 인터넷 오류나 잘못된 입력이면 예외를 일으키고, SDK가 이를 is_error=True 응답으로 바꿔 돌려줌

[관련 교재 절] 15.MCP.md 2.1절(Stateless 원칙), 2.2.1절(resultType, _meta), 2.2.5절(Streamable HTTP 규칙),
  2.3절(Tools), 2.9절(SDK v1 -> v2 대응표: Context 주입, httpx2), 3.2절(간단한 MCP 구현)

[v1 -> v2 변경점]
  - from mcp.server.fastmcp import FastMCP  ->  from mcp.server.mcpserver import MCPServer, Context
  - mcp.get_context()                       ->  핸들러 파라미터로 ctx: Context 주입
  - httpx                                   ->  httpx2 (v2 SDK가 의존하는 차세대 httpx 포크)
  - mcp.run()                               ->  mcp.run(transport="streamable-http", host=..., port=...)

HTTP 전송에서는 stdout이 통신 통로가 아니므로 print()가 통신을 깨뜨리지는 않음.
그래도 STDIO로 바꿔 실행할 때를 대비해 로그는 stderr로만 출력하는 습관을 유지함.
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정임.
# 실제 타입은 필요한 쪽(여기서는 MCP SDK가 도구 입력 형식을 만들 때)이 나중에 해석함.
# 타입 힌트를 다루는 시점만 바꿀 뿐 서버의 동작과는 상관없음. (이 파일의 `-> dict`, `-> None` 같은 표시가 그 대상임)
from __future__ import annotations

import sys

# httpx2: 파이썬에서 HTTP 요청(웹 주소에 접속해 데이터를 받아 오는 일)을 보내는 라이브러리.
# v2 SDK가 내부적으로 쓰는 것과 같은 계열이라 그대로 가져다 씀.
import httpx2
# Context: 지금 처리 중인 '요청 하나'에 대한 정보를 담은 객체의 타입. 아래 get_weather에서 주입받아 씀.
from mcp.server.mcpserver import Context, MCPServer

# 서버 이름("Weather")은 server/discover 응답의 serverInfo.name으로 노출됨. weather_client.py가 이 이름을 출력함.
# instructions는 클라이언트에게 알려 주는 서버 사용 안내문임.
mcp = MCPServer(
    "Weather",
    instructions="wttr.in을 이용해 도시별 현재 날씨와 예보를 제공하는 학습용 서버",
)

# 파일 맨 위에 상수(바뀌지 않는 값)를 모아 두면 나중에 한 곳만 고치면 됨. 이름을 대문자로 쓰는 것이 관례임.
WTTR_BASE = "https://wttr.in"   # 날씨 서비스의 기본 주소
TIMEOUT = 15.0                  # 응답을 최대 몇 초(15초)까지 기다릴지. 넘기면 오류로 처리됨

# 이 MCP 서버가 HTTP 요청을 받을 자리. 클라이언트는 http://{HOST}:{PORT}{MCP_PATH} 주소로 접속함.
#   - HOST "127.0.0.1": 이 컴퓨터 안에서만 접속을 받음. 다른 컴퓨터에서 접속하게 하려면 "0.0.0.0"으로 바꿔야 함
#     (그 경우 인증과 방화벽 설정을 함께 챙겨야 함. 학습용으로는 127.0.0.1이 안전함)
#   - PORT 8000: SDK 기본값임. 다른 프로그램이 이미 쓰고 있으면 다른 번호로 바꾸고 클라이언트 주소도 같이 바꿈
#   - MCP_PATH "/mcp": 교재 2.2.5절의 단일 엔드포인트. 모든 MCP 메시지가 이 한 주소로 POST됨
HOST = "127.0.0.1"
PORT = 8000
MCP_PATH = "/mcp"


# [도우미 함수] _log: 진행 상황을 stderr(오류용 출력 통로)에 한 줄 남김.
#   - 도구가 아니라 서버 내부에서만 쓰는 함수임. 이름 앞의 밑줄(_)은 "내부용"이라는 관례적 표시임
#   - HTTP 전송에서는 메시지가 네트워크(HTTP)로 오가므로 stdout에 글자를 써도 통신이 깨지지 않음.
#     다만 STDIO 전송에서는 stdout이 MCP 메시지 전용 통로라 글자를 섞으면 통신이 깨짐 (교재 2.2.5절 STDIO 규칙).
#     어느 방식으로 실행해도 안전하도록 로그는 stderr로 보내는 습관을 유지함
#   - flush=True로 버퍼에 쌓지 않고 즉시 내보냄. 서버 터미널에서 요청이 올 때마다 바로 보임
def _log(message: str) -> None:
    """서버 터미널의 stderr에 로그를 한 줄 남김."""
    print(message, file=sys.stderr, flush=True)


# [도우미 함수] _fetch_wttr: wttr.in에 접속해 도시의 날씨 JSON을 받아 파이썬 딕셔너리로 돌려줌.
#   - async def: '비동기 함수'임. 인터넷 응답을 기다리는 동안 프로그램 전체가 멈추지 않고 다른 일을 할 수
#     있게 해 줌. 이런 함수를 부를 때는 앞에 await를 붙여 "결과가 올 때까지 여기서 기다려라"라고 표시함
#   - 호출하는 쪽: get_weather, get_forecast (둘 다 같은 서버 JSON을 받아 각자 필요한 부분만 씀)
async def _fetch_wttr(city: str) -> dict:
    """wttr.in에서 도시의 날씨 JSON을 가져옴.

    format=j1 은 wttr.in이 제공하는 JSON 출력 형식임(현재 날씨 + 3일 예보 포함).
    """
    url = f"{WTTR_BASE}/{city}"
    # async with: 접속 도구(AsyncClient)를 열고, 블록이 끝나면 자동으로 닫아 주는 문법임. (파일 열기 with와 같은 원리)
    # follow_redirects=True는 서버가 "주소가 바뀌었으니 저쪽으로 가라"고 안내하면 따라가겠다는 뜻임.
    async with httpx2.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as http:
        # params={"format": "j1"}는 주소 뒤에 ?format=j1을 붙여 줌. 즉 JSON 형식으로 달라는 요청임
        response = await http.get(url, params={"format": "j1"})
        # 응답 코드가 오류(404, 500 등)이면 여기서 예외를 일으킴. 오류인데 정상인 척 계속 진행하는 일을 막음
        response.raise_for_status()
        return response.json()


# [도구] get_weather: 도시 이름을 받아 현재 날씨를 한국어 문장으로 돌려줌.
#   - 클라이언트가 tools/call {"name": "get_weather", "arguments": {"city": "Seoul"}}를 보내면 실행됨
#   - 입력은 city 하나뿐임. ctx는 사람이나 LLM이 채우는 값이 아니라 SDK가 넣어 주는 값이라
#     tools/list의 inputSchema에는 나타나지 않음 (city만 필수 입력으로 보임)
#   - async def 도구이므로 SDK가 await로 끝까지 기다렸다가 결과를 응답으로 만듦 (교재 2.3절 Tools)
@mcp.tool()
async def get_weather(city: str, ctx: Context) -> str:
    """도시 이름으로 현재 날씨를 조회함. 예: get_weather("Seoul")"""
    # Context는 v2에서 핸들러 파라미터로 주입받음 (v1의 mcp.get_context() 대체).
    # 2026-07-28은 stateless이므로 프로토콜 버전과 클라이언트 능력이 '요청마다' 실려 옴.
    # ctx로 그 값을 그대로 읽을 수 있음 — 세션에 저장된 값이 아님에 유의.
    # (쉽게 말해 요청 봉투마다 "나는 이 버전으로 말합니다"라고 적혀 오고, ctx는 그 봉투를 열어 보는 창구임.
    #  봉투(요청)가 바뀌면 값도 바뀔 수 있음. 교재 2.2.1절의 요청 _meta)
    #
    # 참고: ctx.info()/ctx.log()의 Logging 기능은 2026-07-28에서 폐기 예정(SEP-2577)이며
    #       호출 시 MCPDeprecationWarning이 발생함. 그래서 서버 자신의 stderr에 로그를 남김.
    _log(f"[weather] 요청 수신 city={city} protocol={ctx.protocol_version}")

    # try/except: "시도해 보고, 오류가 나면 이쪽에서 처리하라"는 문법임. 인터넷은 언제든 끊길 수 있으므로 필요함.
    # httpx2.HTTPError는 접속 실패, 시간 초과, 오류 응답 같은 통신 관련 오류를 통틀어 가리킴.
    try:
        data = await _fetch_wttr(city)
    except httpx2.HTTPError as exc:
        # MCPError가 아닌 일반 예외는 결과의 is_error=True로 클라이언트에 전달됨.
        # 단, 클라이언트가 받는 content 글자는 아래 메시지가 아니라 고정 문구("Error executing tool get_weather")임.
        # SDK가 일반 예외의 원래 메시지는 서버 stderr 로그에만 남기기 때문임 (SDK 소스 확인).
        # `from exc`는 "원래 오류가 이것이었다"는 꼬리표를 남겨 원인 추적을 돕는 문법임.
        raise RuntimeError(f"날씨 조회 실패({city}): {exc}") from exc

    # wttr.in의 JSON 구조: current_condition(현재 날씨 목록), nearest_area(가장 가까운 지역 목록).
    # 모두 리스트로 오기 때문에 맨 앞 항목([0])을 꺼내고, 그 안의 ["value"]에서 실제 글자를 읽음.
    current = data["current_condition"][0]
    area = data["nearest_area"][0]
    area_name = area["areaName"][0]["value"]
    country = area["country"][0]["value"]
    description = current["weatherDesc"][0]["value"]

    _log(f"[weather] {city} -> {area_name}, {country}")

    # 여러 줄 f-string을 괄호로 묶어 하나의 문자열로 이어 붙임. 이 문자열이 응답의 content 텍스트가 됨.
    # 반환 타입을 str로 했으므로 SDK가 content=[{"type": "text", "text": 이 문자열}]로 감싸 줌.
    return (
        f"{area_name}, {country} 현재 날씨\n"
        f"- 상태: {description}\n"
        f"- 기온: {current['temp_C']}°C (체감 {current['FeelsLikeC']}°C)\n"
        f"- 습도: {current['humidity']}%\n"
        f"- 풍속: {current['windspeedKmph']} km/h ({current['winddir16Point']})\n"
        f"- 관측 시각(UTC): {current['observation_time']}"
    )


# [도구] get_forecast: 도시와 일수(days)를 받아 날짜별 예보를 여러 줄 문장으로 돌려줌.
#   - 클라이언트가 tools/call {"name": "get_forecast", "arguments": {"city": "Busan", "days": 2}}를 보내면 실행됨
#   - days는 `days: int = 3`처럼 기본값이 있어서 생략할 수 있음. 기본값이 있는 파라미터는
#     inputSchema의 required(필수) 목록에 들어가지 않음
#   - days가 1에서 3 사이가 아니면 ValueError를 일으키고, 이는 is_error=True 응답으로 바뀌어 전달됨
#     (클라이언트에는 원래 메시지 대신 고정 문구 "Error executing tool get_forecast"가 감. 원래 메시지는 서버 로그에 남음)
@mcp.tool()
async def get_forecast(city: str, days: int = 3) -> str:
    """도시의 일별 예보를 조회함. days는 1~3만 유효함 (wttr.in 제공 범위)."""
    # `1 <= days <= 3`은 파이썬에서 "1 이상이고 3 이하"를 한 번에 쓰는 비교식임. not을 붙여 범위 밖일 때 막음.
    # 인터넷 요청을 보내기 전에 입력부터 검사해야 쓸데없는 호출을 아낄 수 있음.
    if not 1 <= days <= 3:
        raise ValueError("days는 1에서 3 사이여야 함 (wttr.in은 최대 3일 예보 제공).")

    try:
        data = await _fetch_wttr(city)
    except httpx2.HTTPError as exc:
        raise RuntimeError(f"예보 조회 실패({city}): {exc}") from exc

    area_name = data["nearest_area"][0]["areaName"][0]["value"]
    lines = [f"{area_name} {days}일 예보"]
    # data["weather"]는 날짜별 예보 리스트이고, [:days]는 "앞에서 days개만 자르기"임.
    for day in data["weather"][:days]:
        # hourly는 3시간 간격 8개 구간이므로 인덱스 4가 정오 무렵임.
        # (0시, 3시, 6시, 9시, 12시 ... 순서라서 0부터 세면 다섯 번째인 [4]가 12시임)
        desc = day["hourly"][4]["weatherDesc"][0]["value"]
        lines.append(
            f"- {day['date']}: {desc}, 최저 {day['mintempC']}°C / 최고 {day['maxtempC']}°C"
        )
    # 줄 목록을 줄바꿈 문자로 이어 붙여 문자열 하나로 만들어 돌려줌.
    return "\n".join(lines)


# 이 파일을 직접 실행할 때만 서버를 구동함. __name__ 이 "__main__"이면 직접 실행한 경우임.
if __name__ == "__main__":
    _log(f"[weather] HTTP 서버 시작: http://{HOST}:{PORT}{MCP_PATH}  (끄려면 Ctrl+C)")
    # streamable-http 전송: SDK가 웹 서버(uvicorn)를 띄우고 HOST:PORT의 MCP_PATH 주소에서 POST 요청을 받음.
    # 요청 하나마다 도구를 실행하고 HTTP 응답으로 결과를 돌려줌. Ctrl+C로 끌 때까지 계속 대기함.
    mcp.run(transport="streamable-http", host=HOST, port=PORT, streamable_http_path=MCP_PATH)
