"""여행 플래너 MCP 클라이언트 — MRTR 라운드를 눈으로 확인하는 예제

클라이언트는 elicitation_callback 하나만 등록하면 됨.
서버가 InputRequiredResult를 돌려주면 SDK가 이 콜백으로 사용자 입력을 받아
**원 요청을 새 JSON-RPC id로 다시 보내는** MRTR 왕복을 대신 처리함.

서버가 질문할 때마다 콘솔에서 답을 직접 입력함.
답 대신 '거절'을 입력하면 decline, '취소'를 입력하면 cancel을 서버로 보냄.
  - 1단계(여행지), 2단계(기간과 예산)에서 거절 또는 취소 → 도구 호출 자체가 중단됨
  - 3단계(여행 스타일)에서 거절 또는 취소 → 서버가 직접 받아 "입력이 취소되어 일정을 생성하지 못했습니다"로 응답함

[실행 방법] (hands-on/mcp 폴더에서. 서버는 이 클라이언트가 자식 프로세스로 띄우므로 따로 실행하지 않음)
  python mrtr/client/client.py

[처리 흐름]
  1) 서버(travel_server.py)를 자식 프로세스로 띄워 STDIO로 연결함
  2) list_tools로 도구 목록을 읽어 plan_trip의 입력 필드가 traveler 하나뿐임을 확인함
     (Resolve로 채우는 destination, budget, style은 스키마에 없음)
  3) call_tool("plan_trip", {"traveler": ...}) 한 번 호출 → SDK가 내부에서 요청을 4번 보냄
       요청 1: tools/call           → 서버가 InputRequiredResult(여행지 질문) 응답
       요청 2: tools/call 다시 전송  → inputResponses(여행지 답) + requestState 그대로 → 2단계 질문 응답
       요청 3: 같은 방식              → 3단계 질문 응답
       요청 4: 같은 방식              → 최종 결과(일정)
     질문이 올 때마다 아래 on_elicit 콜백이 불리고, 사용자 답을 돌려주면 SDK가 다음 요청에 실어 줌
  4) 최종 결과 출력

앱(클라이언트)이 할 일은 '질문을 받아 답을 돌려주는 것'뿐임. requestState는 SDK가 열어 보지 않고 그대로 되돌려 보냄
(교재 2.4.2절 클라이언트 요구사항). 관련 교재: 2.4.2절 MRTR, 2.5절 Elicitation, 3.3절 MRTR 실습
"""

# 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입이 필요한 코드가 있을 때만 그쪽이 나중에 해석함. (이 파일에는 그런 코드가 없어 실행 결과와 상관없음)
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

# Client: v2 SDK의 고수준 클라이언트. 연결, 요청 재전송(MRTR) 같은 번거로운 일을 대신 해 줌.
# StdioServerParameters: "어떤 프로그램을 자식 프로세스로 띄울지" 적은 설정. stdio_client: 그 프로세스와 연결하는 전송 계층.
from mcp import Client, StdioServerParameters, stdio_client

# 서버 파일 위치를 이 파일 기준 상대 경로로 계산함 (__file__ = 지금 이 파일, parent.parent = mrtr 폴더).
SERVER_SCRIPT = Path(__file__).resolve().parent.parent / "server" / "travel_server.py"
# 자식 프로세스(서버)의 환경 변수. 한글 출력이 깨지지 않도록 UTF-8을 강제함.
SERVER_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

# 도구 결과의 content 목록(텍스트 블록들)에서 글자만 뽑아 줄바꿈으로 이어 붙이는 도우미.
# getattr(b, "text", str(b)): 블록에 text 속성이 있으면 그 값을, 없으면 블록을 문자열로 바꿔 씀.
def _text(blocks) -> str:
    return "\n".join(getattr(b, "text", str(b)) for b in blocks)


# 답 대신 입력하면 거절 또는 취소로 처리되는 글자와, 그때 서버로 보낼 action 값.
#   decline(거절): 사용자가 질문을 보고 "답하지 않겠다"고 분명히 밝힌 경우
#   cancel(취소) : 사용자가 답을 고르지 않고 질문 창을 닫는 등 그냥 그만둔 경우
STOP_WORDS = {"거절": "decline", "취소": "cancel"}


# 필드 입력 중 '거절' 또는 '취소'가 들어오면 남은 필드를 묻지 않고 바로 빠져나가기 위한 신호(예외).
# 파이썬 문법: Exception을 상속한 클래스를 만들고 raise로 던지면, 바깥의 except가 받아서 처리함.
class StopAnswer(Exception):
    def __init__(self, action: str) -> None:
        super().__init__(action)
        self.action = action  # "decline" 또는 "cancel"


# 서버의 질문 양식(JSON Schema)을 보고 콘솔로 값을 받는 함수.
# 입력: schema(딕셔너리) / 출력: {필드명: 값} 딕셔너리 (서버가 요구한 모양)
# 사용자가 '거절' 또는 '취소'를 입력하면 _ask_field가 StopAnswer를 던지고, 이 함수도 그대로 위로 넘김.
def _prompt_user(schema: dict[str, Any]) -> dict[str, Any]:
    """requested_schema를 보고 콘솔에서 값을 입력받음."""
    answer: dict[str, Any] = {}
    # JSON Schema의 properties = 필드 이름과 설명 목록. 필드마다 한 줄씩 물어봄.
    for name, spec in (schema.get("properties") or {}).items():
        answer[name] = _ask_field(name, spec)
    return answer


# 필드 하나를 물어보고, 서버가 받아 줄 값이 들어올 때까지 다시 물음.
# 스키마에 적힌 조건(정수 여부, 선택지, 최솟값, 최댓값)을 미리 확인해 서버 검증에서 실패하지 않게 함.
# '거절' 또는 '취소'가 들어오면 값 검사보다 먼저 StopAnswer를 던져 질문을 멈춤.
def _ask_field(name: str, spec: dict[str, Any]) -> Any:
    desc = spec.get("description", name)
    enum = spec.get("enum")  # 선택지가 있는 필드(예: 여행 스타일)는 보기를 같이 보여 줌
    lo, hi = spec.get("minimum"), spec.get("maximum")
    hint = f" {enum}" if enum else ""
    if lo is not None and hi is not None:
        hint += f" ({lo} ~ {hi})"
    while True:
        raw = input(f"    - {desc}{hint}: ").strip()
        if raw in STOP_WORDS:
            raise StopAnswer(STOP_WORDS[raw])
        if not raw:
            print("      값을 입력해 주세요.")
            continue
        if enum and raw not in enum:
            print(f"      보기 중 하나를 입력해 주세요: {enum}")
            continue
        if spec.get("type") != "integer":
            return raw
        # 콘솔 입력은 항상 글자(str)이므로, 정수 필드는 int()로 바꿔야 서버 검증을 통과함.
        try:
            value = int(raw)
        except ValueError:
            print("      숫자로 입력해 주세요.")
            continue
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            print(f"      {lo} ~ {hi} 사이 값을 입력해 주세요.")
            continue
        return value


# 서버의 질문이 올 때마다 SDK가 부르는 '콜백 함수'를 만들어 돌려주는 공장 함수.
# (콜백 = 내가 만들어 SDK에 맡겨 두면 SDK가 필요할 때 대신 불러 주는 함수)
def make_callback():
    """elicitation_callback을 만들어 반환함.

    콜백 시그니처: async (context, params) -> ElicitResult 형태의 dict
      params.message         : 서버가 보낸 안내 문구
      params.requested_schema: 응답으로 채워야 할 JSON Schema (평면 객체)
    """
    # 지금이 몇 번째 라운드인지 세는 카운터. 안쪽 함수가 값을 바꿔야 해서 숫자 대신 딕셔너리에 담음
    # (파이썬에서 안쪽 함수가 바깥 변수의 '내용'을 바꾸는 간단한 방법).
    round_no = {"n": 0}

    # on_elicit이 SDK가 실제로 부르는 콜백임. 서버의 질문이 하나 올 때마다 한 번 실행됨.
    # 이 함수가 돌려주는 값이 와이어의 inputResponses 한 항목이 됨:
    #   {"action": "accept", "content": {...}}  또는  {"action": "decline"}  또는  {"action": "cancel"}
    #   (교재 2.4.2절의 InputResponses 예시). 거절과 취소에는 content를 붙이지 않음.
    async def on_elicit(context, params):  # noqa: ANN001 - SDK가 넘겨주는 타입
        round_no["n"] += 1
        n = round_no["n"]
        schema = params.requested_schema
        # requested_schema는 pydantic 모델이 아니라 dict임.
        schema_dict = schema if isinstance(schema, dict) else schema.model_dump(by_alias=True)

        print(f"\n  [MRTR 라운드 {n}] 서버가 추가 입력을 요청함 (resultType=input_required)")
        print(f"    질문: {params.message}")
        print(f"    필요 필드: {list((schema_dict.get('properties') or {}).keys())}")
        print("    (답하지 않으려면 아무 칸에나 '거절', 그만두려면 '취소'를 입력)")

        # try/except: _prompt_user 안에서 StopAnswer가 던져지면 except로 와서 거절 또는 취소를 돌려줌.
        try:
            content = _prompt_user(schema_dict)
        except StopAnswer as stop:
            print(f"    -> {stop.action} 반환")
            return {"action": stop.action}

        print(f"    -> accept 반환: {content}")
        return {"action": "accept", "content": content}

    return on_elicit


# 프로그램의 본체. 서버 연결 → 도구 목록 확인 → plan_trip 호출 → 결과 출력.
# 파이썬 문법: `async with ... as client` 는 '시작할 때 연결을 열고, 블록이 끝나면 (오류가 나도) 자동으로 닫는' 구문.
#   서버 프로세스를 띄우고 정리하는 일을 여기에 맡김. 안에서 쓰는 `await`는 '결과가 올 때까지 기다림'이라는 뜻.
async def main() -> None:
    # 서버를 "현재 파이썬(sys.executable)으로 travel_server.py를 실행하라"는 설정으로 만듦
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        env=SERVER_ENV,
    )

    async with Client(
        stdio_client(params),
        # 서버가 사용자 입력을 요청할 때(elicitation) 불러 줄 콜백을 등록함.
        # 이 콜백을 등록하면 '나는 elicitation을 처리할 수 있다'는 능력(capability)을 서버에 알린 것이 됨.
        elicitation_callback=make_callback(),
        # MRTR 재요청 횟수 상한. 3단계이므로 기본값(10)으로 충분하지만 의미를 드러내기 위해 명시함.
        # 서버가 끝없이 InputRequiredResult만 돌려주는 경우를 막는 안전장치임.
        input_required_max_rounds=10,
    ) as client:
        print(f"서버 연결 완료: {client.server_info.name} / protocol={client.protocol_version}")

        # 도구 목록: Resolve로 채워지는 파라미터는 input schema에 나타나지 않음을 확인
        tools = await client.list_tools()
        print("\n=== 도구 목록 (Resolve 파라미터는 스키마에 없음) ===")
        for tool in tools.tools:
            props = list((tool.input_schema.get("properties") or {}).keys())
            print(f"  - {tool.name}: 입력 필드 {props}")

        print("\n=== plan_trip 호출 시작 (LLM이 채우는 인자는 traveler 하나뿐) ===")
        # 이 한 줄이 위 [처리 흐름] 3)의 요청 1~4를 모두 포함함.
        # 질문이 올 때마다 위 on_elicit이 불리고, 사용자 답과 requestState를 실어 원 요청을 다시 보내는 일은 SDK가 함.
        result = await client.call_tool("plan_trip", {"traveler": "홍길동"})

        print("\n=== 최종 결과 ===")
        print(f"  is_error: {result.is_error}")
        print(_text(result.content))


# 이 파일을 직접 실행했을 때만 아래가 돌아감.
# asyncio.run: 위의 async 함수 main을 실제로 돌려 주는 시작 스위치 (async 함수는 이것으로 실행해야 함)
if __name__ == "__main__":
    asyncio.run(main())
