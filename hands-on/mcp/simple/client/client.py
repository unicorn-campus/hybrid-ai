"""MCP 클라이언트 예제 (계산기 서버 연결 테스트) — MCP Python SDK v2

서버를 별도로 실행하지 않아도 됨. STDIO 전송에서는 클라이언트가 서버 스크립트를
자식 프로세스로 직접 실행하고 stdin/stdout 파이프로 연결함.

흐름:
  1) 서버 연결 (initialize 없음 — 2026-07-28은 stateless)
  2) 서버 정보/능력 확인 (server/discover)
  3) 도구/리소스/프롬프트 목록 조회
  4) 도구 호출(add, divide) 및 에러 도구 호출(divide by zero)
  5) 리소스 읽기(calc://history)
  6) 프롬프트 조회(math_prompt)

[이 파일이 하는 일]
  '클라이언트' 쪽 코드임. 서버(calc_server.py)를 띄우고, MCP 규칙에 맞춰 질문을 던지고, 받은 답을 화면에 출력함.
  실제 서비스에서는 이 역할을 Claude Desktop 같은 AI 앱(Host) 안의 클라이언트가 맡음 (교재 2.1절).
  이 파일은 그 과정을 사람이 눈으로 볼 수 있게 한 단계씩 풀어 놓은 학습용임.

[실행 방법]
  hands-on/mcp 폴더에서 `python simple/client/client.py` (공용 가상환경의 파이썬 사용).
  서버를 먼저 켤 필요 없음. 끝나면 서버 프로세스도 함께 정리됨.

[각 단계에서 와이어(실제 통신)에 오가는 메시지]
  server/discover      -> 서버 이름, 지원 버전, 능력, instructions를 받아 옴
  tools/list           -> add, subtract, multiply, divide 목록과 입력 스키마
  resources/list       -> calc://history, calc://info 목록
  tools/call           -> 도구 실행 요청. 응답은 resultType: "complete"
  resources/read       -> 리소스 내용 읽기
  prompts/list, prompts/get -> 프롬프트 목록, 완성된 프롬프트 글 받기
  (SDK가 위 메시지를 JSON-RPC로 만들어 보내 주므로 이 파일에는 JSON을 직접 다루는 코드가 없음)

[관련 교재 절] 15.MCP.md 2.1절(Stateless 원칙), 2.2.1절(resultType, _meta), 2.2.3절(server/discover),
  2.2.5절(STDIO), 2.3절(Tools/Resources/Prompts 클라이언트 예제), 2.9절(SDK v1 -> v2 대응표), 3.2절

[v1 -> v2 변경점]
  - stdio_client(...) + ClientSession(read, write) 3계층  ->  Client(transport) 단일 진입점
  - await session.initialize()                            ->  불필요 (stateless 프로토콜)
  - result.isError / tools.nextCursor (camelCase)         ->  result.is_error / next_cursor (snake_case)

주의: Client에 '문자열'을 넘기면 Streamable HTTP URL로 해석됨.
      STDIO 서버를 붙일 때는 아래처럼 stdio_client 전송 객체를 넘겨야 함.
"""

# asyncio: 파이썬의 비동기(async/await) 프로그램을 실행해 주는 표준 라이브러리임. 아래 main() 실행에 씀.
import asyncio
import sys
# Path: 파일 경로를 문자열이 아닌 '경로 객체'로 다루게 해 주는 도구임. 운영체제마다 다른 \ 와 / 차이를 대신 처리함.
from pathlib import Path

# Client: v2의 단일 진입점. StdioServerParameters: 서버 실행 명령 정보를 담는 그릇.
# stdio_client: 그 정보로 서버를 자식 프로세스로 띄우는 전송(Transport) 객체를 만듦.
from mcp import Client, StdioServerParameters, stdio_client

# Path(__file__).resolve().parent: 이 파일(client.py)이 위치한 디렉터리의 절대경로.
# 거기서 한 단계 위로 올라가 server/calc_server.py의 절대경로를 구함.
# 절대경로를 쓰는 이유: 클라이언트를 어느 위치에서 실행해도 서버를 항상 찾게 하기 위함.
# (`__file__`은 이 파일 자신의 경로, `/`는 경로를 이어 붙이는 연산자임. 계산 순서는 아래와 같음)
#   client.py의 폴더(simple/client) -> .parent로 한 칸 위(simple) -> / "server" / "calc_server.py"
SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "server" / "calc_server.py"
# 자식 프로세스(서버)에 넘기는 환경변수. PYTHONUTF8와 PYTHONIOENCODING은 서버가 한글을 주고받을 때 글자가
# 깨지지 않도록 UTF-8을 쓰라는 설정임 (특히 Windows에서 필요). SDK는 이 값에 PATH 같은 기본 환경변수만
# 합쳐서 서버에 넘기므로, 필요한 설정은 이렇게 직접 적어 주어야 함.
SERVER_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


# [도우미 함수] _text: MCP 응답의 '콘텐츠 조각 리스트'에서 글자만 뽑아 한 줄 문자열로 합쳐 돌려줌.
#   - 입력 blocks: call_tool 결과의 result.content, 또는 read_resource 결과의 resource.contents
#   - 출력: 조각마다 text를 꺼내 공백으로 이어 붙인 문자열
def _text(blocks) -> str:
    """call_tool/read_resource 결과의 콘텐츠 리스트에서 텍스트만 추출함.

    MCP 응답은 여러 콘텐츠 조각(ContentBlock)의 리스트이며 각 조각에 .text 속성이 있을 수 있음.
    """
    # getattr(item, "text", str(item)): item에 text 속성이 있으면 그 값을, 없으면 item을 문자열로 바꾼 값을 씀.
    # (이미지 같은 글자 없는 조각이 와도 오류 없이 넘어가려는 장치임)
    return " ".join(getattr(item, "text", str(item)) for item in blocks)


# [메인 함수] main: 서버에 연결하고, 목록 조회와 호출을 순서대로 수행하며 결과를 출력함.
#   - async def: 서버와 주고받는 일은 응답을 기다려야 하므로 비동기 함수로 만듦.
#     비동기 함수 안에서 기다려야 하는 동작 앞에는 await를 붙임. "답이 올 때까지 여기서 기다려라"라는 뜻임
async def main() -> None:
    """계산기 MCP 서버에 연결하여 Tools/Resources/Prompts를 차례로 호출함."""

    # StdioServerParameters: 어떤 명령으로 서버를 실행할지 정의함.
    #   command=sys.executable → 지금 client.py를 실행 중인 동일 파이썬(venv) 사용.
    #   args=[서버 스크립트 절대경로] → CWD에 의존하지 않고 서버를 안정적으로 실행.
    # 결과적으로 "python /절대경로/calc_server.py"를 실행하는 것과 같은 효과임.
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        env=SERVER_ENV,
    )

    # stdio_client(params): 서버를 자식 프로세스로 띄우는 '전송(Transport)'을 만듦.
    # Client가 이 전송을 감싸 JSON-RPC 요청/응답을 처리함. initialize 호출은 없음.
    # `async with ... as client`: 블록에 들어갈 때 서버를 띄워 연결하고, 블록을 나갈 때 연결을 닫고 서버를
    # 정리해 주는 문법임. 들어가는 순간 SDK가 서버에 server/discover를 보내 신원과 지원 버전을 알아 둠.
    async with Client(stdio_client(params)) as client:
        print("서버 연결 완료 (initialize 없이 바로 사용 — stateless)")

        # 1) 서버 신원/능력 — server/discover 결과가 Client 속성으로 노출됨
        # 이미 연결할 때 받아 둔 값을 읽는 것이라 여기서 새로 통신하지 않음.
        print("\n=== 서버 정보 (server/discover) ===")
        print(f"  이름/버전 : {client.server_info}")
        print(f"  프로토콜  : {client.protocol_version}")
        print(f"  지시문    : {client.instructions}")

        # 2) 도구 목록 조회
        # tools/list 요청을 보내 서버가 등록한 도구 4개의 이름과 설명(docstring)을 받아 옴.
        # 결과 객체 안의 .tools 리스트가 실제 목록이므로 for문으로 하나씩 꺼내 출력함.
        tools = await client.list_tools()
        print("\n=== 사용 가능한 도구 ===")
        for tool in tools.tools:
            print(f"  - {tool.name}: {tool.description}")

        # 3) 리소스 목록 조회
        # resources/list 요청. 도구와 달리 호출하는 것이 아니라 '읽을 수 있는 주소(URI)' 목록을 받음.
        resources = await client.list_resources()
        print("\n=== 사용 가능한 리소스 ===")
        for res in resources.resources:
            print(f"  - {res.uri}: {res.description}")

        # 4) 도구 호출: add(3, 5)
        # call_tool(이름, 인자 딕셔너리) -> tools/call 요청. 인자는 {"a": 3, "b": 5}로 JSON이 되어 감.
        # 응답은 resultType: "complete"이며 내용은 두 가지 모양으로 함께 옴.
        #   - content: 사람이 읽는 글자 조각 리스트 (예: "8.0")
        #   - structured_content: 기계가 읽기 쉬운 구조화 값 (서버가 반환 타입을 float로 선언했기 때문에 생김)
        print("\n=== 도구 호출: add(3, 5) ===")
        result = await client.call_tool("add", {"a": 3, "b": 5})
        print(f"  content          : {_text(result.content)}")
        print(f"  structured_content: {result.structured_content}")  # snake_case

        # 5) 도구 호출: divide(10, 3)
        # 정상 호출이므로 content에 나눗셈 결과 글자가 들어 있음. 이 계산도 서버의 history에 쌓임.
        print("\n=== 도구 호출: divide(10, 3) ===")
        result = await client.call_tool("divide", {"a": 10, "b": 3})
        print(f"  결과: {_text(result.content)}")

        # 6) 에러 처리 확인: divide(1, 0) → 서버가 ValueError를 던짐 → is_error=True
        # 핵심: 도구가 실패해도 call_tool은 예외를 던지지 않고 '결과 객체'를 돌려줌.
        # 실패 여부는 result.is_error로 확인함. content에는 "Error executing tool divide"라는 고정 문구가 옴.
        # 서버의 원래 오류 메시지는 보안상 클라이언트로 가지 않고 서버 로그(stderr)에만 남음.
        # (실행하면 화면에 서버의 오류 추적 로그가 섞여 보이는데, 자식 서버의 stderr가 그대로 출력되는 것이라 정상임)
        # 그래서 이 줄 뒤에도 프로그램이 계속 진행됨. (교재 2.3절 Tools)
        print("\n=== 도구 호출(에러): divide(1, 0) ===")
        result = await client.call_tool("divide", {"a": 1, "b": 0})
        print(f"  is_error: {result.is_error}")
        print(f"  메시지  : {_text(result.content)}")

        # 7) 리소스 읽기: 위 계산들이 누적된 이력
        # resources/read 요청. 앞서 성공한 add와 divide 두 건만 이력에 있고, 실패한 divide(1, 0)은 계산 전에
        # 막혔으므로 이력에 없음. 읽기 결과는 .contents 조각 리스트라서 _text()로 글자를 뽑음.
        print("\n=== 리소스 읽기: calc://history ===")
        resource = await client.read_resource("calc://history")
        print(f"  {_text(resource.contents)}")

        # 8) 프롬프트 목록 조회
        # prompts/list 요청. 서버가 준비해 둔 '질문 양식' 이름과 설명을 받음.
        prompts = await client.list_prompts()
        print("\n=== 사용 가능한 프롬프트 ===")
        for p in prompts.prompts:
            print(f"  - {p.name}: {p.description}")

        # 9) 프롬프트 조회: math_prompt (완성된 프롬프트 텍스트를 반환, LLM 실행 아님)
        # prompts/get 요청. 빈칸 problem을 채워 보내면 서버가 완성된 질문 문장을 messages 리스트로 돌려줌.
        # 그 첫 메시지의 content.text를 출력함. 실제 앱이라면 이 문장을 LLM에 넘겨 풀이를 받을 것임.
        print("\n=== 프롬프트 조회: math_prompt ===")
        prompt = await client.get_prompt(
            "math_prompt", arguments={"problem": "사과 3개와 5개를 더하면?"}
        )
        print(f"  {prompt.messages[0].content.text}")


# 이 파일을 직접 실행할 때만 main()을 수행함.
if __name__ == "__main__":
    # asyncio.run: async 함수 main()을 이벤트 루프에서 실행하고 끝나면 루프를 정리함.
    # (이벤트 루프는 "기다리는 일들을 번갈아 처리해 주는 관리자"임. main()은 그냥 호출하면 실행되지 않고
    #  이렇게 asyncio.run에 넘겨야 실행됨)
    asyncio.run(main())
