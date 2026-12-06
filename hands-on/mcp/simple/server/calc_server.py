"""계산기 MCP 서버 (MCP Python SDK v2 / MCPServer + STDIO 전송)

MCP 3대 핵심 기능을 한 파일에서 모두 보여주는 예제임.
  - Tools     : 사칙연산 (add, subtract, multiply, divide) — LLM이 호출 판단
  - Resources : 계산 이력/서버 정보 조회 (calc://history, calc://info) — 읽기 전용 데이터
  - Prompts   : 수학 문제 풀이 프롬프트 템플릿 (math_prompt) — 사용자가 선택

[이 파일이 하는 일]
  '서버' 쪽 코드임. 서버는 "내가 할 수 있는 일의 목록"을 MCP 규칙에 맞춰 내놓고,
  클라이언트가 요청하면 그 일을 해서 결과를 돌려줌. 이 파일은 계산기라서 할 수 있는 일은 아래 3종류임.
    1) 도구(Tool)     : 덧셈, 뺄셈, 곱셈, 나눗셈을 실행함
    2) 리소스(Resource): 지금까지의 계산 이력과 서버 소개글을 읽을 수 있게 함
    3) 프롬프트(Prompt): 수학 문제를 넣으면 AI에게 보낼 질문 문장을 완성해 줌

[실행 방법]
  보통 직접 실행하지 않음. simple/client/client.py가 이 파일을 자식 프로세스로 대신 실행함.
  직접 실행하면 (hands-on/mcp 폴더에서 `python simple/server/calc_server.py`) 아무 출력 없이
  멈춘 것처럼 보이는데 정상임. 클라이언트가 보내는 요청을 stdin으로 기다리는 중이기 때문이며 Ctrl+C로 끝냄.

[처리 흐름]
  1) 파일을 읽으면서 MCPServer 객체를 만들고, 데코레이터(@mcp.tool 등)로 도구, 리소스, 프롬프트를 등록함
  2) 맨 아래 mcp.run(transport="stdio")가 서버를 켬. 이제부터 stdin으로 들어오는 한 줄짜리 JSON 요청을 기다림
  3) 클라이언트 요청이 오면 종류에 따라 등록된 함수를 찾아 실행함
       server/discover -> 서버 이름과 능력 안내 (SDK가 알아서 답함)
       tools/list, resources/list, prompts/list -> 등록된 목록 안내 (SDK가 알아서 답함)
       tools/call, resources/read, prompts/get  -> 우리가 만든 함수를 실행
  4) 함수의 반환값을 SDK가 MCP 응답 형식(resultType: "complete")으로 감싸 stdout으로 돌려줌

[관련 교재 절] 15.MCP.md 1.3절(2026-07-28 스펙에서 바뀐 점), 2.1절(Host/Client/Server, Stateless 원칙),
  2.2.1절(resultType), 2.2.5절(STDIO 규칙), 2.3절(Tools/Resources/Prompts), 2.9절(SDK v1 -> v2 대응표),
  3.2절(간단한 MCP 구현)

[v1 -> v2 변경점]
  - from mcp.server.fastmcp import FastMCP   ->  from mcp.server.mcpserver import MCPServer
  - FastMCP("Calculator")                    ->  MCPServer("Calculator")
  - mcp.run()                                ->  mcp.run(transport="stdio")
  v2에서 mcp.server.fastmcp 모듈은 제거되었으므로 v1 코드는 임포트 단계에서 실패함.

STDIO 전송에서는 stdout이 JSON-RPC 채널이므로 print() 등 stdout 출력 금지.
디버깅 로그가 필요하면 반드시 stderr로만 출력해야 함.
"""

# import: 다른 사람이 만든 도구 상자(모듈)에서 필요한 도구를 꺼내 오는 문장임.
# MCPServer는 MCP SDK(mcp 패키지)가 제공하는 '서버 만들기 도우미' 클래스임. (교재 2.9절 v2 대응표)
from mcp.server.mcpserver import MCPServer

# MCPServer: 타입 힌트 + docstring만으로 JSON Schema를 자동 생성하는 MCP 서버 헬퍼.
# 인자 "Calculator"는 server/discover 응답의 serverInfo.name으로 노출되는 서버 이름임.
# instructions는 서버를 쓰는 쪽(클라이언트, LLM)에게 보여 주는 한 줄 사용 안내문이며,
# server/discover 응답에 함께 실려 감 (client.py가 client.instructions로 읽어 출력함).
mcp = MCPServer("Calculator", instructions="사칙연산과 계산 이력 조회를 제공하는 학습용 서버")

# 계산 이력 저장용 모듈 전역 리스트. 도구 실행마다 한 줄씩 누적되어 Resource로 노출됨.
# `history: list[str]`은 "문자열을 담는 리스트"라는 타입 힌트(읽는 사람용 표시)이며, 처음에는 비어 있음.
# 주의: 이 이력은 서버 프로세스의 메모리에만 있음. MCP 프로토콜이 세션을 만들어 저장하는 것이 아니므로
# 서버 프로세스가 끝나면 사라짐 (교재 2.1절 Stateless 원칙: 프로토콜은 상태를 기억하지 않음).
history: list[str] = []


# ---------------------------------------------------------------------------
# Tools (실행 가능한 함수 — 호출 판단은 LLM, 실제 호출은 AI 앱)
# ---------------------------------------------------------------------------
# 도구는 "부탁받으면 실제로 무언가를 하는 함수"임. 계산도 하고, 이력도 쌓으므로 값이 바뀔 수 있음
# (교재 2.3절 Tools). 리소스와 달리 '실행'이 목적이라는 점이 다름.

# [도구] add: a와 b를 더한 값을 돌려줌.
#   - 클라이언트가 tools/call {"name": "add", "arguments": {"a": 3, "b": 5}}를 보내면 실행됨
#   - 응답은 {"resultType": "complete", "content": [{"type": "text", ...}], "isError": false} 모양임
#
# @mcp.tool(): 이 함수를 MCP '도구'로 등록함. 함수의 타입 힌트(a: float, b: float)와
# docstring이 tools/list 응답의 inputSchema/description으로 자동 변환됨.
#   - 데코레이터란 함수 바로 위에 @이름 으로 붙여 "이 함수를 등록/개조해 줘"라고 부탁하는 문법임
#   - `a: float`는 "a는 실수여야 함", `-> float`는 "돌려주는 값도 실수"라는 표시임.
#     SDK가 이 표시를 읽어 잘못된 타입의 입력을 막아 줌
#   - 기본값이 없는 a, b는 '필수 입력'으로 등록됨 (교재 2.3절)
#   - `def`(async 아님)로 만들어도 SDK가 별도 작업 스레드에서 실행해 주므로 서버가 멈추지 않음
@mcp.tool()
def add(a: float, b: float) -> float:
    """두 수를 더함."""
    result = a + b
    # f-string(f"...{값}...")은 중괄호 안의 값을 문자열 속에 끼워 넣는 문법임. 예: "3.0 + 5.0 = 8.0"
    history.append(f"{a} + {b} = {result}")
    return result


# [도구] subtract: a에서 b를 뺀 값을 돌려줌. 호출 방식과 응답 모양은 add와 같음.
@mcp.tool()
def subtract(a: float, b: float) -> float:
    """두 수를 뺌."""
    result = a - b
    history.append(f"{a} - {b} = {result}")
    return result


# [도구] multiply: a와 b를 곱한 값을 돌려줌. 이력에는 곱셈 기호 ×로 남김.
@mcp.tool()
def multiply(a: float, b: float) -> float:
    """두 수를 곱함."""
    result = a * b
    history.append(f"{a} × {b} = {result}")
    return result


# [도구] divide: a를 b로 나눈 값을 돌려줌.
#   - 클라이언트가 tools/call {"name": "divide", "arguments": {"a": 10, "b": 2}}를 보내면 실행됨
#   - b가 0이면 예외를 일으킴. SDK가 이 예외를 잡아 결과의 is_error=True로 바꿔 돌려주므로
#     서버 프로세스는 죽지 않음 (교재 2.3절 Tools)
#   - 이때 클라이언트가 받는 응답은 {"isError": true, "content": [{"type": "text", "text": "Error executing tool divide"}]}
#     모양이며, 실패해도 JSON-RPC 에러가 아니라 '정상 응답 안에 실패 표시가 든 것'임.
#   - 주의: 일반 예외(ValueError 등)는 SDK가 내부 정보 보호를 위해 원래 메시지("0으로 나눌 수 없음.")를 클라이언트에
#     보내지 않고 위의 고정 문구만 보냄. 원래 메시지와 오류 내용은 서버의 stderr 로그에만 남음 (SDK 소스 확인).
#     LLM에게 사유를 알리고 싶으면 일반 예외 대신 SDK의 ToolError를 일으켜야 메시지가 content에 담김.
@mcp.tool()
def divide(a: float, b: float) -> float:
    """두 수를 나눔. 0으로 나누면 ValueError 발생."""
    # 0 나눗셈은 ZeroDivisionError 대신 명시적 ValueError로 처리.
    # v2에서 MCPError가 아닌 일반 예외는 결과의 is_error=True로 클라이언트에 전달됨.
    # (파이썬의 `raise`는 일부러 오류를 일으켜 "여기서 중단"을 알리는 문장임. 메시지는 서버 로그에 남음)
    # 계산 전에 미리 막는 이유: 0으로 나누기는 수학적으로 정의되지 않기 때문임.
    if b == 0:
        raise ValueError("0으로 나눌 수 없음.")
    result = a / b
    history.append(f"{a} ÷ {b} = {result}")
    return result


# ---------------------------------------------------------------------------
# Resources (읽기 전용 데이터 — URI로 접근)
# ---------------------------------------------------------------------------
# 리소스는 "읽기만 하는 자료"임. 도구와 달리 계산이나 변경을 시키지 않고, 주소(URI)를 알려 주면
# 내용을 돌려줌. 주소 모양은 "스킴://이름"이며 파일 경로나 웹 주소와 비슷하게 생각하면 됨 (교재 2.3절 Resources).

# [리소스] calc://history: 지금까지의 계산 이력을 번호를 붙여 문자열 하나로 돌려줌.
#   - 클라이언트가 resources/read {"uri": "calc://history"}를 보내면 실행됨
#   - 아직 계산한 적이 없으면 안내 문구를 돌려줌
#
# @mcp.resource("URI"): 함수를 읽기 전용 리소스로 등록함. 클라이언트는 이 URI로
# read_resource()를 호출하여 반환 문자열을 받아감. calc:// 는 임의로 정한 스킴임.
# 등록된 목록은 resources/list 응답으로 안내됨.
@mcp.resource("calc://history")
def get_history() -> str:
    """지금까지의 계산 이력을 번호와 함께 반환함."""
    if not history:
        return "계산 기록이 없습니다."
    # enumerate(history)는 (인덱스, 값) 쌍을 반환하므로 1부터 시작하는 번호를 붙임.
    # 인덱스는 0부터 시작하므로 i + 1로 보정함. "\n".join(...)은 각 줄을 줄바꿈 문자로 이어 붙임.
    return "\n".join(f"{i + 1}. {h}" for i, h in enumerate(history))


# [리소스] calc://info: 서버 버전과 지원 연산을 알려 주는 고정 소개글을 돌려줌.
#   - 입력이 없고 항상 같은 글을 돌려주므로 '정적 리소스'임. history 같은 상태를 읽지 않음.
@mcp.resource("calc://info")
def get_info() -> str:
    """계산기 서버의 버전·지원 연산 등 메타 정보를 반환함."""
    return "Calculator MCP Server v2.0 (MCP 2026-07-28)\n지원 연산: 덧셈, 뺄셈, 곱셈, 나눗셈"


# ---------------------------------------------------------------------------
# Prompts (재사용 가능한 프롬프트 템플릿 — 사용자가 선택)
# ---------------------------------------------------------------------------
# 프롬프트는 "자주 쓰는 질문 양식"임. 빈칸(인자)만 채우면 AI에게 보낼 문장이 완성됨.
# 도구는 LLM이 필요하다고 판단해 호출하지만, 프롬프트는 사람이 고른다는 점이 다름 (교재 2.3절 Prompts).

# [프롬프트] math_prompt: 수학 문제 문장을 받아 "단계별로 풀어 달라"는 완성된 질문 글을 돌려줌.
#   - 클라이언트가 prompts/get {"name": "math_prompt", "arguments": {"problem": "..."}}를 보내면 실행됨
#   - 돌려주는 것은 AI의 풀이 결과가 아니라 '질문 문장 자체'임. 이 문장을 실제로 AI에 보내는 일은
#     클라이언트 앱이 맡음.
#
# @mcp.prompt(): 함수를 프롬프트 템플릿으로 등록함. get_prompt() 호출 시 인자를 받아
# '완성된 프롬프트 텍스트'를 반환함 (LLM 실행 결과가 아니라 프롬프트 문자열 자체임).
# 기본값이 없는 problem은 필수 인자로 등록됨 (prompts/list 응답의 arguments 목록에 나옴).
@mcp.prompt()
def math_prompt(problem: str) -> str:
    """수학 문제를 단계별로 풀도록 유도하는 프롬프트를 생성함."""
    # 괄호 안에 문자열을 줄줄이 적으면 파이썬이 하나의 긴 문자열로 이어 붙임.
    # \n은 줄바꿈이고, 마지막 f"..."는 problem 값을 문장에 끼워 넣음.
    return (
        "다음 수학 문제를 단계별로 풀어주세요.\n"
        "계산이 필요하면 계산기 도구(add/subtract/multiply/divide)를 활용하세요.\n\n"
        f"문제: {problem}"
    )


# 이 파일을 직접 실행할 때만 서버를 구동함 (import 시에는 실행되지 않음).
# __name__은 파이썬이 정해 주는 이름표이며, 파일을 직접 실행하면 "__main__"이 됨.
if __name__ == "__main__":
    # v2에서는 전송 방식을 run()의 인자로 지정함 (v1은 생성자 인자였음).
    # stdin/stdout으로 개행 구분 JSON-RPC 메시지를 주고받음.
    # transport(전송)는 메시지를 실어 나르는 통로를 뜻하며, "stdio"는 표준 입출력(키보드 입력과 화면 출력에 쓰는
    # 통로)을 파이프로 이어 쓰는 방식임. 같은 컴퓨터의 자식 프로세스와 대화할 때 쓰임 (교재 2.2.5절 STDIO).
    # 이 줄부터 프로그램은 요청을 기다리며 계속 돌고, 클라이언트가 stdin을 닫으면 끝남.
    mcp.run(transport="stdio")
