"""여행 플래너 MCP 서버 — MRTR(Multi Round-Trip Requests) 실습

MCP 2026-07-28에서 서버는 클라이언트에게 '역방향 JSON-RPC 요청'을 보낼 수 없음.
추가 입력이 필요하면 `resultType: "input_required"`인 InputRequiredResult를 반환하고,
클라이언트가 입력을 담아 **원 요청을 다시 보내는** 것이 MRTR 패턴임.

이 서버는 여행 계획에 필요한 정보를 3단계로 나누어 물어봄.
  1단계) 여행지   : 국가 / 도시
  2단계) 기간과 예산 : 며칠 / 총예산(만원)   ← 1단계 답을 알아야 질문을 만들 수 있음
  3단계) 스타일    : 여행 스타일 / 동행자 수  ← 2단계 답을 알아야 질문을 만들 수 있음

각 단계가 앞 단계의 답에 의존하므로 한 번에 묶어 물을 수 없고,
**InputRequiredResult가 3회 발생 + 클라이언트 재요청이 3회 발생**함.

[핵심 구현]
  - Resolve(fn) : 파라미터를 LLM 인자가 아니라 리졸버 함수로 채움.
                  Resolve로 선언한 파라미터는 도구의 input schema에 노출되지 않으므로
                  LLM이 값을 지어낼 수 없음.
  - Elicit(msg, schema) : 리졸버가 "이건 사용자에게 물어봐야 한다"고 알리는 마커.
  - RequestStateSecurity : 라운드 간 상태를 담는 requestState를 AES-256-GCM으로
                  봉인/검증함. 스펙이 요구하는 무결성 보호, 만료, 요청 바인딩을 프레임워크가 수행함.

STDIO 전송이므로 stdout 출력 금지. 로그는 stderr로만 남김.

[실행 방법]
  이 서버는 직접 실행하지 않음. 클라이언트가 자식 프로세스로 띄워 줌.
  (hands-on/mcp 폴더에서)  python mrtr/client/client.py

[처리 흐름] plan_trip 도구 한 번 호출이 실제로는 네 번의 요청으로 이어짐
  요청 1) 클라이언트: tools/call plan_trip {traveler}
          서버: 여행지 답이 없음 → InputRequiredResult(inputRequests=여행지 질문, requestState=봉인된 상태) 응답
  요청 2) 클라이언트: 같은 tools/call + inputResponses(여행지 답) + requestState 그대로
          서버: requestState를 검증하고 여행지 답을 복원 → 이제 예산 질문을 만들 수 있음 → 다시 InputRequiredResult
  요청 3) 위와 같은 방식으로 스타일 질문까지 도착
  요청 4) 세 답이 모두 모임 → 도구 본문이 실행되어 일정 문자열을 최종 결과로 응답
  서버는 라운드 사이에 아무것도 기억하지 않음(stateless). 앞 답은 requestState에 담겨 클라이언트를 한 바퀴 돌고 옴.

관련 교재: 15.MCP.md 2.1절(Stateless 원칙), 2.2.1절(resultType), 2.2.5절(STDIO 규칙),
          2.4.2절(MRTR), 2.5절(Elicitation), 2.9절(v2 Resolve/Elicit 예제), 3.3절(MRTR 실습)
"""

# 아래 import 한 줄 설명
#   from __future__ import annotations : 파이썬이 함수를 정의할 때 타입 힌트를 바로 계산하지 않고
#       글자 그대로 보관하게 하는 설정. 실제 타입은 필요한 쪽(여기서는 MCP SDK와 pydantic)이 나중에 해석함.
#       그래서 Python 버전에 상관없이 `Elicit[Destination]` 같은 타입 표기를 안전하게 쓸 수 있음.
from __future__ import annotations

import os
import sys
# Annotated: 타입에 꼬리표(부가 정보)를 붙이는 표기. 파이썬은 꼬리표를 읽기만 할 뿐 아무 일도 하지 않음.
#   이 파일에서는 MCP SDK가 그 꼬리표(Resolve)를 읽고 매개변수 값을 채우는 동작을 함.
from typing import Annotated, Literal

# MCPServer는 서버 본체, Context는 요청 정보(프로토콜 버전 등)를 담은 객체임.
# Resolve, Elicit, ElicitationResult, AcceptedElicitation은 아래 리졸버 구조에서 설명함.
from mcp.server.mcpserver import (
    AcceptedElicitation,
    Context,
    Elicit,
    ElicitationResult,
    MCPServer,
    Resolve,
)
from mcp.server.request_state import RequestStateSecurity

# pydantic: 파이썬 클래스로 '데이터의 모양(필드 이름, 타입, 허용 범위)'을 정의하고 검사해 주는 라이브러리.
# BaseModel을 상속한 클래스가 사용자에게 받을 입력 양식(JSON Schema)이 됨.
from pydantic import BaseModel, Field


# 로그 출력 전용 함수. STDIO 서버에서 print()를 그냥 쓰면 안 되는 이유가 아래 주석과 docstring에 있음.
def _log(message: str) -> None:
    """STDIO에서 stdout은 JSON-RPC 채널이므로 로그는 stderr로만 출력함.

    Windows에서 stderr가 파이프로 리다이렉트되면 콘솔 chcp 설정과 무관하게
    시스템 ANSI 코드페이지(cp949 등)로 인코딩되어 한글 로그가 깨짐 -> UTF-8 고정.
    """
    # file=sys.stderr : 표준 에러 스트림으로 보냄. 표준 출력(stdout)은 JSON-RPC 메시지 전용이라
    #                   여기에 글자가 섞이면 클라이언트가 메시지를 읽다가 깨짐 (교재 2.2.5절 STDIO 규칙).
    # flush=True      : 버퍼에 쌓아 두지 않고 즉시 내보냄.
    print(message, file=sys.stderr, flush=True)


# Windows에서만 stderr 글자 인코딩을 UTF-8로 맞춤 (위 _log docstring의 이유)
if sys.platform == "win32":
    sys.stderr.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------------------
# requestState 보호 정책
# ---------------------------------------------------------------------------
# 스펙: 서버는 클라이언트가 되돌려주는 requestState를 '공격자 통제 입력'으로 취급해야 하며,
#       인가/자원접근/비즈니스 로직에 영향을 준다면 HMAC 또는 AEAD로 무결성을 보호해야 함.
# SDK: RequestStateSecurity(keys=[...])를 주면 AES-256-GCM으로 봉인하고,
#      만료(ttl), 요청 바인딩, audience, principal 검증까지 프레임워크가 대신 수행함.
#
# 쉬운 설명: requestState는 서버가 클라이언트에게 맡기는 '봉인된 봉투'임.
#   - 봉투 안에는 지금까지 받은 답이 들어 있고, 클라이언트는 열어 보지 않고 그대로 되돌려줌.
#   - 클라이언트는 봉투를 열 열쇠가 없으므로 내용을 고치면 서버가 알아챔 (변조 검증 실패 → 거부).
#   - 봉투에는 유효 시간(ttl)도 있어서 오래된 봉투는 거부됨.
#   (봉투 비유의 한계: 봉투는 한 번 쓰고 버리는 느낌이지만, 실제로는 만료 전까지 다시 제시해도 통과할 수 있음.
#    교재 2.4.2절: 재전송 창을 좁힐 뿐 1회성을 보장하지는 않음)
# os.environ.get : 환경 변수를 읽음. 설정돼 있지 않으면 None이 되어 아래 else 쪽으로 감.
_KEY = os.environ.get("MCP_REQUEST_STATE_KEY")
if _KEY:
    # 운영 환경: 고정 키를 주입해야 서버 인스턴스가 여러 대여도 서로의 상태를 풀 수 있음.
    # ttl=300.0 : 봉투 유효 시간 300초(5분). 이 시간이 지난 requestState는 거부됨.
    request_state_security = RequestStateSecurity(keys=[_KEY], ttl=300.0)
    _log("[travel] requestState 보호: 고정 키(AES-256-GCM), ttl=300s")
else:
    # 학습/단일 프로세스용: 프로세스 로컬 임시 키.
    # 프로세스를 재시작하면 이전 requestState는 검증에 실패함(= 재전송 공격 방어와 동일 효과).
    request_state_security = RequestStateSecurity.ephemeral()
    _log("[travel] requestState 보호: 임시 키(ephemeral). 운영에서는 MCP_REQUEST_STATE_KEY 사용 권장")

# 서버 본체를 만듦. 첫 인자는 서버 이름(클라이언트가 client.server_info.name으로 읽음),
# instructions는 클라이언트(LLM)에게 알려 주는 서버 사용 안내문,
# request_state_security는 위에서 정한 requestState 봉인 정책임.
mcp = MCPServer(
    "TravelPlanner",
    instructions="여행 계획에 필요한 정보를 단계별로 물어보고 일정을 생성하는 서버",
    request_state_security=request_state_security,
)


# ---------------------------------------------------------------------------
# 각 단계에서 사용자에게 받을 입력 스키마
# ---------------------------------------------------------------------------
# 주의: form 모드 elicitation 스키마는 '평면 객체 + 원시 타입'만 허용됨.
#       중첩 객체나 객체 배열은 스펙상 사용할 수 없음.
#
# 아래 세 클래스는 '사용자에게 받을 입력 양식'임. 와이어에서는 inputRequests 안의
# requestedSchema(JSON Schema)로 바뀌어 클라이언트에 전달됨 (교재 2.4.2절, 2.5절).
# 클래스 정의 방법: `class 이름(BaseModel):` 아래에 `필드명: 타입 = Field(...)` 를 줄줄이 적음.
# Field(ge=1, le=30): ge는 '이상', le는 '이하'. 범위를 벗어난 답은 검증에서 거부됨.
class Destination(BaseModel):
    """1단계: 여행지"""

    country: str = Field(description="여행할 국가 (예: 일본)")
    city: str = Field(description="여행할 도시 (예: 오사카)")


class Budget(BaseModel):
    """2단계: 기간과 예산"""

    days: int = Field(ge=1, le=30, description="여행 기간(일)")
    budget_manwon: int = Field(ge=10, le=5000, description="1인 총예산(만원)")


class Style(BaseModel):
    """3단계: 여행 스타일과 동행자"""

    # Literal[...] : 이 네 값 중 하나만 허용. 스키마에서는 선택지 목록(enum)이 됨.
    style: Literal["휴양", "관광", "미식", "액티비티"] = Field(description="여행 스타일")
    companions: int = Field(ge=0, le=10, description="동행자 수(본인 제외)")


# ---------------------------------------------------------------------------
# 리졸버 — 앞 단계 결과에 의존하므로 라운드가 순차로 나뉨
# ---------------------------------------------------------------------------
# 리졸버(resolver) = '도구 파라미터 하나를 채워 주는 함수'. 여기서는 모두 "사용자에게 물어봐라"(Elicit)를 돌려줌.
# 라운드가 나뉘는 원리: 리졸버의 매개변수가 다른 리졸버의 결과를 요구(Resolve)하면,
#   SDK는 그 앞 리졸버의 답을 받은 뒤에야 뒤 리졸버를 실행할 수 있음.
#   그래서 ask_destination → ask_budget → ask_style 사슬이 라운드 3개로 쪼개짐.
# 파이썬 문법: `async def` 는 '기다리는 동안 다른 일을 할 수 있는 함수'(코루틴). 호출할 때 `await`를 붙여 결과를 받음.
#   SDK가 이 함수들을 알아서 await 하므로 여기서는 async def만 적으면 됨.
#
# [리졸버 1] 여행지 질문. 의존하는 리졸버가 없으므로 1라운드에 바로 질문이 나감.
async def ask_destination() -> Elicit[Destination]:
    """1단계 질문. 의존성이 없으므로 첫 라운드에 바로 발송됨."""
    # 이 로그가 요청마다 반복되는 이유: 서버는 상태를 기억하지 않으므로 재요청이 올 때마다
    #   리졸버 함수 본문을 처음부터 다시 실행함. 이미 답을 받은 질문은 requestState에서 복원해
    #   '다시 묻지 않을 뿐', 함수 자체는 다시 불림 (실행하면 1단계 로그가 4번 찍힘).
    _log("[travel] 1단계 질문 생성: 여행지")
    # Elicit(안내 문구, 입력 양식 클래스) → 와이어의 elicitation/create 요청(mode: form)이 됨.
    return Elicit("어느 국가, 어느 도시로 여행하시나요?", Destination)


# [리졸버 2] 예산 질문. 매개변수 destination이 ask_destination의 결과에 의존하므로
#   SDK는 1라운드(여행지) 답을 받은 뒤에야 이 질문을 보낼 수 있음 → 라운드가 하나 더 생김.
#   서버는 1라운드 답을 기억하지 않고 requestState에 봉인해 앱에 맡겼다가 다시 받아 씀 (교재 2.4.2절)
# 파이썬 문법: `Annotated[타입, 부가정보]` 는 타입에 꼬리표를 붙이는 문법.
#   여기서는 "타입은 Destination이고, 값은 Resolve(ask_destination)로 채운다"는 꼬리표임.
#   파이썬 자체는 이 꼬리표로 아무것도 하지 않음. 실제로 움직이는 쪽은 MCP SDK임.
#   SDK가 함수를 부르기 전에 꼬리표를 읽고 ask_destination을 먼저 실행해 사용자에게 묻고,
#   그 답(Destination 객체)을 destination 자리에 넣어 ask_budget을 부름.
#   그래서 꼬리표를 지우면 SDK가 값을 채울 방법을 몰라 질문 순서가 깨짐.
async def ask_budget(
    destination: Annotated[Destination, Resolve(ask_destination)],
) -> Elicit[Budget]:
    """2단계 질문. 질문 문구에 1단계 답이 들어가므로 1단계가 끝나야 만들 수 있음."""
    # 여기서 destination은 이미 사용자가 답한 Destination 객체임 (destination.city 처럼 바로 읽을 수 있음).
    _log(f"[travel] 2단계 질문 생성: {destination.city} 기간·예산")
    return Elicit(
        f"{destination.country} {destination.city} 여행의 기간(일)과 1인 예산(만원)을 알려주세요.",
        Budget,
    )


# [리졸버 3] 스타일 질문. ask_budget의 결과(2라운드 답)에 의존하므로 3라운드에야 나감.
#   Annotated[Budget, Resolve(ask_budget)] 꼬리표도 위와 같음. SDK가 이를 읽고 ask_budget의 답을 budget에 넣음.
async def ask_style(
    budget: Annotated[Budget, Resolve(ask_budget)],
) -> Elicit[Style]:
    """3단계 질문. 2단계 답에 의존하므로 다시 한 라운드가 더 필요함."""
    _log(f"[travel] 3단계 질문 생성: {budget.days}일 일정 스타일")
    return Elicit(
        f"{budget.days}일 일정의 여행 스타일과 동행자 수를 알려주세요.",
        Style,
    )


# ---------------------------------------------------------------------------
# 일정 생성 (LLM 없이 규칙 기반 — 실습의 초점은 MRTR 프로토콜임)
# ---------------------------------------------------------------------------
# 스타일별로 하루에 한 가지씩 돌려 가며 배정할 활동 목록 (dict[스타일 이름, 활동 리스트])
_ACTIVITY: dict[str, list[str]] = {
    "휴양": ["호텔 조식 후 늦은 기상", "스파·온천", "해변/공원 산책", "루프탑 바"],
    "관광": ["랜드마크 투어", "박물관·미술관", "구시가지 도보 여행", "야경 명소"],
    "미식": ["현지 시장 아침", "미슐랭/로컬 맛집 점심", "디저트 카페", "이자카야·펍 저녁"],
    "액티비티": ["트레킹", "자전거 투어", "수상 레저", "야간 러닝"],
}


# 세 답(여행지, 예산, 스타일)을 받아 일정 문자열을 만드는 일반 함수. MCP와 무관한 순수 계산임.
# 입력: Destination, Budget, Style 객체 / 출력: 여러 줄짜리 문자열
def _build_itinerary(dest: Destination, budget: Budget, style: Style) -> str:
    per_day = budget.budget_manwon / budget.days  # 1일 예산 = 총예산 / 일수
    people = style.companions + 1  # 동행자 수에 본인을 더함
    plans = _ACTIVITY[style.style]

    lines = [
        f"=== {dest.country} {dest.city} {budget.days}일 여행 일정 ===",
        f"- 스타일 : {style.style}",
        f"- 인원   : {people}명 (동행 {style.companions}명)",
        f"- 예산   : 1인 {budget.budget_manwon}만원 (1일 약 {per_day:.1f}만원)",
        f"- 총예산 : {budget.budget_manwon * people}만원",
        "",
    ]
    for day in range(1, budget.days + 1):
        # 나머지 연산(%)으로 활동 목록을 빙글빙글 돌려 씀: 5일차면 목록을 한 바퀴 돌고 다시 첫 활동
        activity = plans[(day - 1) % len(plans)]
        lines.append(f"[{day}일차] {activity}")
    lines.append("")
    lines.append("※ 본 일정은 학습용 규칙 기반 생성 결과임.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 도구
# ---------------------------------------------------------------------------
# @mcp.tool() : 장식자(데코레이터). 아래 함수를 MCP '도구'로 등록함. 함수 이름이 도구 이름(plan_trip)이 되고
#   매개변수가 input schema가 됨. docstring은 LLM에게 보내는 도구 설명이 됨.
#   도구를 등록할 때 SDK가 매개변수마다 Annotated 꼬리표를 읽음. Resolve 꼬리표가 붙은 매개변수는
#   'SDK가 사용자에게 물어 채울 칸'으로 분류해 input schema에서 빼고, 도구가 불리면 리졸버를 실행해 값을 넣음.
@mcp.tool()
async def plan_trip(
    traveler: str,
    destination: Annotated[Destination, Resolve(ask_destination)],
    budget: Annotated[Budget, Resolve(ask_budget)],
    style: Annotated[ElicitationResult[Style], Resolve(ask_style)],
    ctx: Context,
) -> str:
    """여행 일정을 만듦. 필요한 정보는 사용자에게 단계별로 물어봄.

    LLM이 채우는 인자는 traveler 하나뿐임.
    destination/budget/style은 Resolve로 채워지므로 input schema에 나타나지 않음.
    """
    # 매개변수 다섯 개의 출처
    #   traveler    : 여행자명. 일반 매개변수 → LLM(또는 호출자)이 tools/call의 arguments로 직접 줌. 스키마에 보임.
    #   destination : Resolve 매개변수 → 리졸버가 사용자에게 물어서 채움. 스키마에 안 보임.
    #   budget      : 위와 같음 (ask_budget 사슬)
    #   style       : 위와 같음. 단 타입이 ElicitationResult라서 거절도 받을 수 있음 (아래 설명)
    #   ctx         : SDK가 요청 정보를 담아 넣어 주는 Context. 스키마에 안 보임.
    # Resolve 매개변수가 스키마에 안 보이는 이유: input schema는 'LLM이 채울 칸' 목록임.
    #   사용자 답은 LLM이 지어내면 안 되므로, 서버가 칸 자체를 숨기고 SDK가 앱을 통해 사용자에게 직접 물어 채움.
    #   (클라이언트가 list_tools로 확인하면 plan_trip의 입력 필드는 traveler 하나뿐임)
    #
    # Annotated[Destination, ...]처럼 모델 타입을 그대로 쓰면 accept된 값이 바로 주입되고,
    # decline/cancel이면 도구 호출 자체가 중단됨.
    # 반대로 Annotated[ElicitationResult[Style], ...]처럼 쓰면 accept/decline/cancel을 직접 분기할 수 있음.
    #
    # isinstance(값, 클래스): 값이 그 클래스의 객체인지 검사함.
    #   AcceptedElicitation이 아니면 사용자가 decline(거절) 또는 cancel(취소)한 것임.
    if not isinstance(style, AcceptedElicitation):
        _log(f"[travel] 3단계 거절/취소: {type(style).__name__}")
        # 오류를 던지지 않고 정상 결과 문자열로 안내함 (클라이언트에서는 is_error=False로 보임)
        return "여행 스타일 입력이 취소되어 일정을 생성하지 못했습니다."

    # 여기까지 오면 세 답이 모두 모인 마지막 요청(요청 4)임.
    # ctx.protocol_version은 이 요청이 사용한 프로토콜 버전. 매 요청의 _meta에 담겨 오므로 서버가 기억할 필요 없음.
    _log(f"[travel] 모든 입력 수집 완료 (protocol={ctx.protocol_version})")
    # style.data : 사용자가 accept한 실제 Style 객체. (destination, budget은 이미 풀린 객체로 들어옴)
    return f"{traveler}님을 위한 일정입니다.\n\n" + _build_itinerary(
        destination, budget, style.data
    )


# 두 번째 도구: 이번 요청에 실려 온 프로토콜 버전과 클라이언트 능력을 그대로 보여 줌.
# 교재 2.1절/2.2.2절의 Stateless 원칙 확인용: 2026-07-28에는 initialize 핸드셰이크가 없고,
# 모든 요청이 스스로 버전과 능력(_meta)을 들고 오므로 서버는 연결 상태를 따로 저장하지 않음.
@mcp.tool()
def echo_protocol(ctx: Context) -> str:
    """이 요청의 프로토콜 버전과 클라이언트 능력을 그대로 돌려줌 (stateless 확인용)."""
    return (
        f"protocol_version={ctx.protocol_version}\n"
        f"client_capabilities={ctx.client_capabilities}"
    )


# 이 파일을 직접 실행했을 때만 서버를 시작함 (다른 파일이 import 하면 시작하지 않음).
# transport="stdio": 표준 입출력으로 JSON-RPC 메시지를 주고받는 방식. 클라이언트가 이 프로세스를 자식으로 띄움.
if __name__ == "__main__":
    mcp.run(transport="stdio")
