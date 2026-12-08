"""gpt-image-mcp: OpenAI GPT Image 모델 기반 이미지 생성과 편집 MCP 서버 (STDIO 전용).

[이 파일이 하는 일]
  교재 밖 추가 실습임. 앞의 simple 예제(계산기, 날씨)가 "MCP 서버의 기본 모양"이었다면, 이 파일은
  "유료 외부 AI 서비스(OpenAI 이미지 API)를 MCP 도구로 감싸는" 예제임.
  AI 앱이 "이런 그림을 그려 줘"라고 하면 이 서버가 OpenAI에 요청하고, 받은 그림을 내 컴퓨터의
  gpt-images/images 폴더에 파일로 저장한 뒤 파일 경로를 돌려줌.

  제공하는 것 (MCP 3대 기능을 모두 씀. 교재 2.3절 Tools, Resources, Prompts):
    - 도구      : generate_image (글로 새 이미지 만들기), edit_image (기존 이미지 고치기, 합치기)
    - 리소스    : images://recent (최근 만든 이미지 목록), config://server (서버 설정 확인)
    - 프롬프트  : textbook_illustration_style, technical_diagram_style, photorealistic_style (그림 설명 양식)

[실행 방법]
  - 필요한 것: OpenAI API 키(gpt-images/.env 파일의 OPENAI_API_KEY 또는 같은 이름의 환경변수), 인터넷 연결
  - 주의: 이미지를 생성하거나 편집할 때마다 OpenAI 요금이 나갈 수 있음. API 키는 코드나 대화에 적지 않음
  - 직접 실행하면 (hands-on/mcp 폴더에서 `python gpt-images/server.py`) 요청을 기다리며 멈춰 있음. 정상임.
    보통은 Claude Code 같은 AI 앱에 MCP 서버로 등록해서 씀 (등록 방법은 gpt-images/README.md 참고)

[처리 흐름] (generate_image 도구 호출 한 번 기준)
  1) AI 앱이 tools/call {"name": "generate_image", "arguments": {"prompt": "...", ...}}를 보냄
  2) _get_client()가 .env에서 API 키를 읽어 OpenAI 클라이언트를 만듦. 키가 없으면 안내문을 돌려주고 끝냄
  3) OpenAI 이미지 API를 호출함 (여기서 비용 발생)
  4) _save_images()가 받은 그림 데이터를 파일로 저장하고 이력(.history.json)에 기록함
  5) _format_success()가 저장한 파일 경로 목록을 문장으로 만들어 돌려줌
  6) SDK가 그 문장을 {"resultType": "complete", "content": [{"type": "text", ...}]}로 감싸 응답함

[관련 교재 절] 15.MCP.md 2.2.5절(STDIO 규칙), 2.3절(Tools/Resources/Prompts),
  2.7절(보안: 비밀값 다루기), 2.9절(SDK v1 -> v2 대응표: FastMCP -> MCPServer)
"""

# 파이썬이 함수를 정의할 때 타입 힌트(`-> list[dict]` 같은 표시)를 바로 계산하지 않고 글자 그대로 보관하게 하는 설정.
# 실제 타입은 필요한 쪽(여기서는 MCP SDK가 도구 입력 형식을 만들 때)이 나중에 해석함.
# 서버 동작에는 영향이 없고 `OpenAI | None` 같은 새 표기를 안전하게 쓰기 위해 둠.
from __future__ import annotations

import json
import os
# ExitStack: 열어야 할 파일이 몇 개일지 미리 모를 때, 여러 개를 한꺼번에 열고 한꺼번에 닫아 주는 도구임.
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

# load_dotenv: .env 파일에 적어 둔 `이름=값` 줄을 읽어 환경변수로 등록해 주는 라이브러리 함수임.
from dotenv import load_dotenv
# v2에서는 mcp.server 아래에서도 MCPServer를 바로 가져올 수 있음 (교재 2.9절).
from mcp.server import MCPServer
# OpenAI SDK의 오류 종류들. 아래 _format_openai_error에서 어떤 오류인지 구분하는 데 씀.
from openai import AuthenticationError, BadRequestError, OpenAI, OpenAIError

# ---------------------------------------------------------------------------
# 경로 / 상수
# ---------------------------------------------------------------------------

# 이 파일(server.py)이 있는 폴더를 기준으로 경로를 잡음. 어디서 실행해도 같은 폴더를 가리킴.
# .resolve()는 상대경로를 절대경로로 바꿔 줌. `/`는 경로를 이어 붙이는 연산자임.
BASE_DIR = Path(__file__).parent.resolve()
ENV_PATH = BASE_DIR / ".env"                    # API 키를 적어 두는 파일 (Git에 올리면 안 됨)
IMAGES_DIR = BASE_DIR / "images"                # 만든 이미지를 저장하는 폴더
HISTORY_PATH = BASE_DIR / ".history.json"       # 만든 이미지 기록(이력)을 저장하는 파일

# 서버가 켜질 때 이미지 폴더가 없으면 만듦. parents=True는 중간 폴더도 함께 만든다는 뜻,
# exist_ok=True는 이미 있어도 오류를 내지 않는다는 뜻임.
IMAGES_DIR.mkdir(parents=True, exist_ok=True)

# 2026-07-16 기준 공식 문서(developers.openai.com/api/docs/models/gpt-image-2) 확인 결과
# gpt-image-2가 최신 GPT Image 모델임 (gpt-image-1, gpt-image-1-mini, gpt-image-1.5 이후 버전).
MODEL_NAME = "gpt-image-2"

MAX_HISTORY = 100        # 이력 파일에 남길 최대 건수. 넘치면 오래된 것부터 버림
MAX_RECENT_LIST = 20     # images://recent 리소스가 보여 줄 최대 건수
API_KEY_HELP_URL = "https://platform.openai.com/api-keys"   # 키 발급 안내 주소 (오류 안내문에 넣음)

# mcp>=2.0.0 (2026-07-28 스펙): FastMCP는 MCPServer로 이름이 변경됨. 데코레이터 API는 동일.
# 인자 "gpt-image-mcp"는 server/discover 응답의 serverInfo.name으로 노출되는 서버 이름임.
mcp = MCPServer("gpt-image-mcp")


# ---------------------------------------------------------------------------
# 공통 유틸리티
# ---------------------------------------------------------------------------
# 아래 함수들은 도구가 아니라 도구들이 함께 쓰는 '내부 도우미'임. 이름 앞의 밑줄(_)은
# "이 파일 안에서만 쓰는 함수"라는 관례적 표시이며, @mcp.tool() 등이 붙지 않았으므로 MCP에 노출되지 않음.


# [도우미] _load_history: 이력 파일(.history.json)을 읽어 리스트로 돌려줌.
#   - 파일이 없거나 내용이 깨져 있으면 오류 대신 빈 리스트를 돌려줌 (처음 실행할 때도 안전하게 동작하게 함)
def _load_history() -> list[dict]:
    if not HISTORY_PATH.exists():
        return []
    # try/except: 시도해 보고 오류가 나면 except 쪽으로 가는 문법임. JSON 형식이 깨졌거나(JSONDecodeError)
    # 파일을 읽을 수 없을 때(OSError)는 빈 리스트로 대신함.
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


# [도우미] _append_history: 새 이력 항목들을 기존 이력 뒤에 붙여 파일에 다시 저장함.
#   - 이력이 MAX_HISTORY(100건)를 넘으면 뒤쪽 100건만 남기고 오래된 것은 버림
def _append_history(entries: list[dict]) -> None:
    history = _load_history()
    history.extend(entries)
    if len(history) > MAX_HISTORY:
        # history[-100:]은 "리스트의 뒤에서 100개"를 뜻하는 슬라이싱임 (가장 최근 100건)
        history = history[-MAX_HISTORY:]
    # ensure_ascii=False는 한글을 \uXXXX 같은 부호가 아닌 글자 그대로 저장한다는 뜻, indent=2는 보기 좋게 들여쓰기함
    HISTORY_PATH.write_text(
        json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# [도우미] _get_client: OpenAI 클라이언트를 만들어 (클라이언트, 오류문구) 한 쌍으로 돌려줌.
#   - 성공하면 (클라이언트, None), API 키가 없으면 (None, 안내 문구)를 돌려줌
#   - 도구 함수들이 `client, err = _get_client()`로 받아서 err가 있으면 그 문구를 그대로 응답으로 돌려줌
#   - 반환 타입 `tuple[OpenAI | None, str | None]`은 "두 값의 묶음이고 각각 없을 수도 있다"는 표시임
def _get_client() -> tuple[OpenAI | None, str | None]:
    # .env 파일을 읽어 환경변수로 등록함. override=True라서 이미 있는 같은 이름의 환경변수보다 .env 값이 우선함.
    # 도구를 부를 때마다 읽으므로 서버를 켠 뒤에 .env를 고쳐도 다음 호출부터 반영됨.
    load_dotenv(ENV_PATH, override=True)
    # 환경변수에서 키를 꺼내 앞뒤 공백을 지움. 없으면 빈 문자열("")이 됨.
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    # 빈 문자열은 파이썬에서 False로 취급되므로 `not api_key`는 "키가 비어 있다"는 뜻임
    if not api_key:
        # 보안 원칙: API 키는 코드, 대화, 도구 인자에 적지 않고 .env나 환경변수로만 전달함 (교재 2.7절).
        # 그래서 안내문도 "키를 대화창으로 보내지 말라"고 알려 줌. 키를 도구의 입력 인자로 받지 않는 이유임.
        return None, (
            "OpenAI API 키가 설정되어 있지 않습니다. "
            f"{API_KEY_HELP_URL} 에서 API 키를 발급받은 뒤, "
            "서버 폴더의 .env 파일이나 OPENAI_API_KEY 환경변수에 직접 설정해 주세요. "
            "API 키를 대화창이나 도구 인자로 보내지 마세요."
        )
    return OpenAI(api_key=api_key), None


# [도우미] _format_openai_error: OpenAI 호출 중 생긴 예외를 사용자가 읽을 한국어 안내문으로 바꿈.
#   - isinstance(exc, X)는 "exc가 X 종류의 오류인가?"를 묻는 문법임
#   - 위에서부터 차례로 검사하므로 구체적인 종류(키 오류, 요청 오류)를 먼저, 넓은 종류(OpenAIError)를 나중에 둠
def _format_openai_error(exc: Exception) -> str:
    if isinstance(exc, AuthenticationError):
        # API 키가 틀렸거나 만료된 경우
        return (
            "OpenAI API 키가 유효하지 않습니다. .env 파일이나 OPENAI_API_KEY "
            "환경변수의 값을 직접 확인해 주세요. "
            f"(발급: {API_KEY_HELP_URL})"
        )
    if isinstance(exc, BadRequestError):
        # 요청 내용이 잘못된 경우(예: 지원하지 않는 크기). exc.message가 있으면 그것을, 없으면 예외 전체를 보여 줌
        return f"요청이 올바르지 않습니다: {exc.message if hasattr(exc, 'message') else exc}"
    if isinstance(exc, OpenAIError):
        # 그 밖의 OpenAI 쪽 오류(네트워크, 한도 초과 등)
        return f"OpenAI API 호출 중 오류가 발생했습니다: {exc}"
    # OpenAI와 무관한 예상 밖의 오류
    return f"이미지 처리 중 알 수 없는 오류가 발생했습니다: {exc}"


# [도우미] _next_free_path: 이미 있는 파일을 덮어쓰지 않도록, 비어 있는 파일 경로를 찾아 돌려줌.
#   - "시각_번호.확장자" 이름을 만들고, 같은 이름이 이미 있으면 번호를 1씩 올려 가며 빈 이름을 찾음
#   - 예: 20261207_101530_1.png가 있으면 20261207_101530_2.png
def _next_free_path(timestamp: str, index: int, ext: str) -> Path:
    candidate = IMAGES_DIR / f"{timestamp}_{index}.{ext}"
    # while: 조건이 참인 동안 계속 반복함. 같은 이름의 파일이 있는 동안 번호를 올림.
    while candidate.exists():
        index += 1
        candidate = IMAGES_DIR / f"{timestamp}_{index}.{ext}"
    return candidate


# [도우미] _save_images: OpenAI가 돌려준 그림 데이터를 파일로 저장하고, 저장 정보 목록을 돌려줌.
#   - result: OpenAI 응답. result.data 안에 그림이 1개 이상 들어 있고, 각 그림은 base64 글자로 옴
#   - 저장 정보(file_path, created_at, prompt, operation, model)는 이력 파일에도 함께 기록함
def _save_images(
    result, output_format: str, prompt: str, operation: str
) -> list[dict]:
    # base64: 그림 같은 이진 데이터를 글자로 바꿔 전달하는 방식임. 받은 글자를 원래 그림 데이터로 되돌릴 때 씀.
    # 함수 안에서 import하는 것도 허용되며, 이 함수가 불릴 때 처음 가져옴.
    import base64

    # 현재 시각을 "20261207_101530" 형태의 글자로 만듦. 파일 이름에 써서 파일마다 이름이 달라지게 함.
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    saved: list[dict] = []
    # enumerate(..., start=1): 그림을 하나씩 꺼내면서 1부터 시작하는 번호 i를 함께 줌
    for i, item in enumerate(result.data, start=1):
        image_bytes = base64.b64decode(item.b64_json)
        path = _next_free_path(timestamp, i, output_format)
        path.write_bytes(image_bytes)
        saved.append(
            {
                "file_path": str(path),
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "prompt": prompt,
                "operation": operation,
                "model": MODEL_NAME,
            }
        )
    _append_history(saved)
    return saved


# [도우미] _format_success: 저장한 파일 경로들을 "완료" 문장 하나로 만들어 돌려줌. 이것이 도구의 응답 글자가 됨.
def _format_success(saved: list[dict]) -> str:
    lines = ["이미지 생성이 완료되었습니다."]
    for entry in saved:
        lines.append(f"- {entry['file_path']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 도구 (Tools)
# ---------------------------------------------------------------------------
# 도구는 "부탁받으면 실제로 일을 하는 함수"임 (교재 2.3절 Tools). 이 파일의 두 도구는 OpenAI를 호출해 비용이
# 들고 파일을 만드는 '부작용이 있는 도구'이므로, 교재의 권장대로 실행 전에 사용자 승인을 받는 것이 좋음
# (Human-in-the-loop, README의 안내와 같음).
#
# 오류를 다루는 방식에 주의: calc_server.py는 예외를 일으켜 SDK가 is_error=True로 바꾸게 했지만,
# 이 파일의 도구들은 예외를 일으키지 않고 오류 안내문을 '그냥 반환'함. 그러면 응답의 is_error는 False(정상)로
# 오고 content에 안내문이 들어 있음. 호출한 AI가 안내문을 그대로 읽고 사용자에게 설명할 수 있다는 장점이 있음.


# [도구] generate_image: 글(prompt)만으로 새 이미지를 만들어 저장하고, 저장된 파일 경로를 돌려줌.
#   - AI 앱이 tools/call {"name": "generate_image", "arguments": {"prompt": "푸른 바다의 일러스트"}}를 보내면 실행됨
#   - 입력: prompt(필수), size, quality, n, output_format(모두 기본값이 있어 생략 가능)
#   - 출력: "이미지 생성이 완료되었습니다.\n- 파일경로" 형태의 글, 또는 오류 안내문
#   - docstring의 Args 설명은 tools/list 응답의 도구 설명으로 AI에게 전달됨. 그래서 docstring은 그대로 둠
@mcp.tool()
def generate_image(
    prompt: str,
    size: str = "auto",
    quality: str = "auto",
    n: int = 1,
    output_format: str = "png",
) -> str:
    """텍스트 설명만으로 새 이미지를 생성합니다.

    Args:
        prompt: 만들고 싶은 이미지에 대한 상세한 설명.
        size: 이미지 크기 (예: "1024x1024", "auto").
        quality: 이미지 품질 ("low", "medium", "high", "auto").
        n: 생성할 이미지 개수 (1~4).
        output_format: 저장 형식 ("png", "webp", "jpeg").
    """
    # 1단계: 클라이언트 준비. API 키가 없으면 비용이 드는 호출을 하지 않고 안내문만 돌려줌.
    client, err = _get_client()
    if err:
        return err

    # 2단계: OpenAI 호출(비용 발생). 호출 중 오류가 나면 서버가 죽지 않도록 잡아서 안내문으로 바꿈.
    # max(1, min(n, 4))는 n을 1에서 4 사이로 맞추는 방법임. min으로 4를 넘지 않게 하고, max로 1 아래로 내려가지 않게 함.
    # 사용자가 100장을 요청해도 4장까지만 만들어 비용 폭주를 막음.
    try:
        result = client.images.generate(
            model=MODEL_NAME,
            prompt=prompt,
            size=size,
            quality=quality,
            n=max(1, min(n, 4)),
            output_format=output_format,
        )
    except Exception as exc:
        return _format_openai_error(exc)

    # 3단계: 받은 그림을 파일로 저장하고 이력에 기록한 뒤, 경로를 알리는 문장으로 응답함.
    saved = _save_images(result, output_format, prompt, operation="generate")
    return _format_success(saved)


# [도구] edit_image: 기존 이미지 1장을 설명대로 고치거나, 여러 장을 참고해 새 이미지 하나로 합성함.
#   - AI 앱이 tools/call {"name": "edit_image", "arguments": {"prompt": "...", "image_paths": ["C:/a.png"]}}를 보내면 실행됨
#   - 입력: prompt와 image_paths(필수), mask_path(고칠 영역을 표시한 선택용 그림 파일), size, quality, output_format
#   - 이미지 1장이면 operation은 "edit", 2장 이상이면 "composite"(합성)으로 이력에 기록됨
#   - `list[str]`은 문자열 목록, `str | None`은 "문자열이거나 없음(None)"이라는 타입 힌트이며
#     `= None`이 기본값이므로 mask_path는 생략할 수 있음
#   - 주의: image_paths는 이 서버가 실행되는 컴퓨터의 파일 경로임. 파일을 읽어 OpenAI로 전송하게 됨
@mcp.tool()
def edit_image(
    prompt: str,
    image_paths: list[str],
    mask_path: str | None = None,
    size: str = "auto",
    quality: str = "auto",
    output_format: str = "png",
) -> str:
    """기존 이미지를 설명에 따라 수정하거나, 여러 이미지를 참고해 새 이미지로 합성합니다.

    Args:
        prompt: 수정/합성하고 싶은 내용에 대한 상세한 설명.
        image_paths: 원본으로 사용할 이미지 파일 경로 목록 (1개=수정, 2개 이상=합성).
        mask_path: 수정할 영역을 투명하게 표시한 마스크 PNG 경로 (선택, 단일 이미지 수정 시에만 사용).
        size: 이미지 크기 (예: "1024x1024", "auto").
        quality: 이미지 품질 ("low", "medium", "high", "auto").
        output_format: 저장 형식 ("png", "webp", "jpeg").
    """
    client, err = _get_client()
    if err:
        return err

    # 입력 검사 단계: 비용이 드는 호출 전에 흔한 실수를 미리 걸러 냄. 아래 세 검사 모두 안내문을 돌려주고 끝냄.
    # 1) 이미지 경로가 하나도 없는 경우 (빈 목록은 False로 취급되므로 `not image_paths`로 검사)
    if not image_paths:
        return "수정/합성할 이미지 경로가 최소 1개 필요합니다."

    # 2) 존재하지 않는 파일이 섞인 경우. 리스트 컴프리헨션(대괄호 안의 for문)으로
    #    "파일이 아닌 경로만" 골라 목록을 만듦. is_file()은 "실제 파일이 있는가?"를 확인함.
    missing = [p for p in image_paths if not Path(p).is_file()]
    if missing:
        return f"다음 이미지 파일을 찾을 수 없습니다: {', '.join(missing)}"

    # 3) 마스크 경로를 줬는데 파일이 없는 경우. `mask_path and ...`는 마스크를 준 경우에만 뒤 검사를 함.
    if mask_path and not Path(mask_path).is_file():
        return f"마스크 파일을 찾을 수 없습니다: {mask_path}"

    try:
        # with ExitStack() as stack: 파일을 몇 개 열지 미리 모를 때 쓰는 방법임.
        # stack.enter_context(open(...))로 연 파일은 이 with 블록이 끝나면(오류가 나도) 모두 자동으로 닫힘.
        # 파일을 열어 둔 채 닫지 않는 실수를 막아 줌. "rb"는 글자가 아닌 그림 데이터를 그대로 읽는 방식임.
        with ExitStack() as stack:
            opened_images = [
                stack.enter_context(open(p, "rb")) for p in image_paths
            ]
            # dict(...)로 API에 넘길 인자 묶음을 먼저 만들고, 조건에 따라 항목을 더한 뒤 한 번에 넘김.
            # 이미지가 1장이면 파일 하나를, 2장 이상이면 파일 목록을 image 인자로 넘김 (한 줄짜리 조건식).
            kwargs = dict(
                model=MODEL_NAME,
                image=opened_images if len(opened_images) > 1 else opened_images[0],
                prompt=prompt,
                size=size,
                quality=quality,
                output_format=output_format,
            )
            # 마스크를 줬을 때만 mask 항목을 추가함
            if mask_path:
                kwargs["mask"] = stack.enter_context(open(mask_path, "rb"))
            # **kwargs: 딕셔너리를 `이름=값, 이름=값` 형태로 풀어서 함수에 넘기는 문법임 (OpenAI 호출, 비용 발생)
            result = client.images.edit(**kwargs)
    except Exception as exc:
        return _format_openai_error(exc)

    # 이미지 2장 이상이면 합성(composite), 1장이면 수정(edit)으로 이력에 구분해서 남김
    operation = "composite" if len(image_paths) > 1 else "edit"
    saved = _save_images(result, output_format, prompt, operation=operation)
    return _format_success(saved)


# ---------------------------------------------------------------------------
# 데이터 (Resources)
# ---------------------------------------------------------------------------
# 리소스는 "읽기만 하는 자료"임 (교재 2.3절 Resources). 도구와 달리 OpenAI를 호출하지 않으므로 비용이 없음.
# 이 파일의 리소스 두 개는 주소가 고정이라 {name} 같은 변수 부분이 없음.


# [리소스] images://recent: 최근에 만든 이미지 기록을 최신순으로 최대 20건, JSON 글자로 돌려줌.
#   - 클라이언트가 resources/read {"uri": "images://recent"}를 보내면 실행됨
#   - images://는 이 서버가 임의로 정한 주소 스킴임
@mcp.resource("images://recent")
def list_recent_images() -> str:
    """최근 생성/편집된 이미지 목록 (최대 20개, 최신순)을 반환합니다."""
    history = _load_history()
    # reversed(history)는 순서를 뒤집어(최신이 앞으로) 주고, [:20]은 앞에서 20개만 자름.
    # reversed는 리스트를 바로 주지 않으므로 list()로 감싸 리스트로 바꿈.
    recent = list(reversed(history))[:MAX_RECENT_LIST]
    return json.dumps(recent, ensure_ascii=False, indent=2)


# [리소스] config://server: 서버의 현재 설정(모델, 저장 경로, 이력 개수 등)을 JSON 글자로 돌려줌.
#   - API 키 값 자체는 절대 담지 않고, 설정됐는지 여부(true/false)만 담음. 키가 화면이나 AI의 대화에
#     노출되지 않게 하려는 장치임 (교재 2.7절 보안)
@mcp.resource("config://server")
def get_server_config() -> str:
    """현재 서버 설정값(모델, 저장 경로, 이력 관리 정책 등)을 반환합니다."""
    load_dotenv(ENV_PATH, override=True)
    config = {
        "server_name": "gpt-image-mcp",
        "model": MODEL_NAME,
        "images_dir": str(IMAGES_DIR),
        "history_path": str(HISTORY_PATH),
        "max_history": MAX_HISTORY,
        "max_recent_list": MAX_RECENT_LIST,
        # bool(...)은 값을 True/False로 바꿈. 키가 있으면 True, 비어 있으면 False. 키 값은 내보내지 않음.
        "api_key_configured": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
        "history_count": len(_load_history()),
    }
    return json.dumps(config, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# 프롬프트 (Prompts)
# ---------------------------------------------------------------------------
# 프롬프트는 "자주 쓰는 질문 양식"임 (교재 2.3절 Prompts). 주제(topic) 같은 빈칸만 채우면 이미지 설명 문장이
# 완성됨. 호출하면 AI의 응답이 아니라 '완성된 문장'을 돌려주며, 그 문장을 쓸지는 사용자나 앱이 정함.
# 세 프롬프트 모두 prompts/get {"name": "...", "arguments": {...}}로 호출하며, 이 문장을 generate_image의
# prompt 인자로 넘기면 일관된 스타일의 이미지를 만들 수 있음.


# [프롬프트] textbook_illustration_style: 주제를 넣으면 교재와 보고서용 심플한 일러스트 설명 문장을 만들어 줌.
@mcp.prompt()
def textbook_illustration_style(topic: str) -> str:
    """교재·보고서에 어울리는 심플한 일러스트 스타일 프롬프트를 만들어 줍니다."""
    # 괄호 안에 문자열을 줄줄이 적으면 하나로 이어 붙음. f""는 {topic} 자리에 입력값을 끼워 넣음.
    return (
        f"{topic}을(를) 표현하는 교재/보고서용 일러스트. "
        "플랫 디자인, 단순한 도형과 선, 차분한 파스텔 색상 팔레트, "
        "불필요한 디테일 없이 핵심 개념을 명확하게 전달하는 구도. "
        "배경은 단색 또는 아주 옅은 그라데이션."
    )


# [프롬프트] technical_diagram_style: 주제를 넣으면 기술 다이어그램과 설계도 스타일의 설명 문장을 만들어 줌.
@mcp.prompt()
def technical_diagram_style(topic: str) -> str:
    """기술 다이어그램·설계도 스타일 프롬프트를 만들어 줍니다."""
    return (
        f"{topic}에 대한 기술 다이어그램/설계도. "
        "깔끔한 벡터 라인 드로잉, 화이트보드 또는 청사진(blueprint) 스타일, "
        "구성 요소 간 화살표와 라벨로 흐름과 관계를 명확히 표시, "
        "모노톤 또는 2~3색으로 제한된 색상, 격자 배경."
    )


# [프롬프트] photorealistic_style: 피사체를 넣으면 사진처럼 사실적인 이미지 설명 문장을 만들어 줌.
#   - 다른 둘과 달리 인자 이름이 topic이 아니라 subject임. prompts/get에서 인자 이름을 맞춰 보내야 함.
@mcp.prompt()
def photorealistic_style(subject: str) -> str:
    """사진처럼 사실적인 이미지 스타일 프롬프트를 만들어 줍니다."""
    return (
        f"{subject}를 담은 사진처럼 사실적인 이미지. "
        "자연광 또는 스튜디오 조명, 실제 카메라로 촬영한 듯한 심도(depth of field), "
        "고해상도 질감 표현, 과장되지 않은 자연스러운 색감과 구도."
    )


# ---------------------------------------------------------------------------
# 엔트리 포인트
# ---------------------------------------------------------------------------

# 이 파일을 직접 실행할 때만 서버를 켬 (다른 파일에서 import하면 실행되지 않음).
# __name__은 파이썬이 정해 주는 이름표이며, 파일을 직접 실행하면 "__main__"이 됨.
if __name__ == "__main__":
    # transport="stdio": 표준 입출력(stdin과 stdout)으로 한 줄짜리 JSON-RPC 메시지를 주고받는 방식임 (교재 2.2.5절).
    # stdout은 MCP 메시지 전용 통로라서 이 파일에도 print()가 없음. 로그가 필요하면 stderr로 보내야 함.
    # 이 줄부터 서버는 요청을 기다리며 계속 돌고, 클라이언트가 stdin을 닫으면 끝남.
    mcp.run(transport="stdio")
