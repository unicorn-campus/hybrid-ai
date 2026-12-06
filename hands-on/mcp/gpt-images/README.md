# GPT Image MCP 추가 실습

이 실습은 MCP 도구가 외부 AI 서비스와 연결되는 과정을 확인하기 위한 선택 실습임.

텍스트로 이미지를 만들거나 기존 이미지를 편집하고, 결과를 로컬 파일로 저장함.

앞의 기본 실습과 달리 OpenAI API 키와 인터넷 연결이 필요하며 실제 호출 비용이 발생할 수 있음.

## 제공 기능

| 구분 | 이름 | 하는 일 | 외부 호출과 비용 |
|---|---|---|---|
| 도구 | `generate_image` | 텍스트 설명으로 새 이미지 생성 | 있음 |
| 도구 | `edit_image` | 이미지 수정 또는 여러 이미지 합성 | 있음 |
| 리소스 | `images://recent` | 최근 이미지 이력 최대 20개 조회 | 없음 |
| 리소스 | `config://server` | 모델명과 저장 경로 등 서버 설정 조회 | 없음 |
| 프롬프트 | `textbook_illustration_style` | 교재와 보고서용 설명문 생성 | 없음 |
| 프롬프트 | `technical_diagram_style` | 기술 다이어그램용 설명문 생성 | 없음 |
| 프롬프트 | `photorealistic_style` | 사실적인 사진용 설명문 생성 | 없음 |

이미지 생성과 편집은 파일을 만들고 비용도 발생시키는 쓰기 작업임.

도구를 호출하기 전에 사용할 설명과 이미지 수를 확인하고, 사용자의 승인을 받은 뒤 실행하는 방식 권장.

## 설치

모든 명령은 저장소의 `hands-on/mcp` 폴더에서 실행함.

기본 실습에서 만든 공용 `.venv`에 이미지 실습 의존성만 추가함.

### Windows PowerShell

```powershell
./.venv/Scripts/python.exe -m pip install -r gpt-images/requirements.txt
```

### macOS와 Linux

```bash
./.venv/bin/python -m pip install -r gpt-images/requirements.txt
```

## API 키 준비

OpenAI의 [API 키 관리 페이지](https://platform.openai.com/api-keys)에서 키를 준비함.

API 키는 대화창, 프롬프트 또는 MCP 도구 인자로 전달하지 않음.

`gpt-images/.env` 파일을 직접 만들고 아래 형식으로 저장함.

```dotenv
OPENAI_API_KEY=YOUR_OPENAI_API_KEY
```

`YOUR_OPENAI_API_KEY`를 실제 값으로 바꾸되 해당 파일을 Git에 추가하지 않음.

이미 시스템 환경변수 `OPENAI_API_KEY`를 사용한다면 `.env` 파일 생략 가능.

## 단독 실행

다음 명령은 STDIO 서버를 실행해 요청을 기다리는 상태로 전환함.

서버가 멈춘 것처럼 보여도 정상이며, 확인을 마치면 `Ctrl+C`로 종료함.

### Windows PowerShell

```powershell
./.venv/Scripts/python.exe gpt-images/server.py
```

### macOS와 Linux

```bash
./.venv/bin/python gpt-images/server.py
```

## Claude Code 또는 Codex에 등록

아래 명령은 사용자 환경의 MCP 설정을 바꾸므로 필요한 클라이언트 명령 하나만 직접 실행함.

명령을 실행하기 전에 현재 위치가 `hands-on/mcp`인지 확인함.

### Windows PowerShell

```powershell
# Claude Code
claude mcp add --scope local gpt-image-mcp -- "$PWD\.venv\Scripts\python.exe" "$PWD\gpt-images\server.py"

# Codex
codex mcp add gpt-image-mcp -- "$PWD\.venv\Scripts\python.exe" "$PWD\gpt-images\server.py"
```

### macOS와 Linux

```bash
# Claude Code
claude mcp add --scope local gpt-image-mcp -- "$(pwd)/.venv/bin/python" "$(pwd)/gpt-images/server.py"

# Codex
codex mcp add gpt-image-mcp -- "$(pwd)/.venv/bin/python" "$(pwd)/gpt-images/server.py"
```

등록 후 `claude mcp list` 또는 `codex mcp list`에서 `gpt-image-mcp` 확인 가능.

이 안내를 검증하는 과정에서는 사용자 MCP 설정을 실제로 변경하지 않음.

## 실행 결과

- 생성 또는 편집한 이미지: `gpt-images/images/`
- 최근 작업 이력: `gpt-images/.history.json`
- 로컬 API 키: `gpt-images/.env`

세 파일과 폴더는 `.gitignore`에 포함되어 저장소에 올라가지 않음.

서버는 `gpt-image-2` 모델을 사용하며 결과 이미지의 경로만 MCP 응답으로 반환함.

## 개발 프롬프트

서버를 처음부터 다시 만들어 보는 지시문은 [PROMPT.md](PROMPT.md)에서 확인 가능.

장표가 가리키는 원본은
[unicorn-campus/ai-automation의 개발 프롬프트][original-prompt]임.

[original-prompt]: https://github.com/unicorn-campus/ai-automation/blob/main/prompts/4회차/gpt-image-mcp.md

## 검증 범위

MCP Python SDK 2.3.0 환경에서 STDIO 연결, 도구 2개, 리소스 2개, 프롬프트 3개 목록 조회를 확인함.

API 키가 없는 상태에서 이미지 생성 요청이 외부 API를 호출하지 않고 설정 안내를 반환하는 것도 확인함.

실제 이미지 생성과 편집은 비용 발생을 피하기 위해 이 복사본 검증에서 수행하지 않음.
