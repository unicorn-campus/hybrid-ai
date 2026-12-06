# 프롬프트 예제: GPT Image MCP 서버 개발

아래 프롬프트는 이미지 생성과 편집 기능을 MCP 서버로 만드는 과정을 연습하기 위한 예시임.

API 키는 대화에 입력하지 않고 로컬 `.env` 파일 또는 환경변수로만 준비함.

실제 이미지 호출은 비용이 발생하므로 사용자가 테스트 실행을 명시적으로 승인한 경우에만 수행함.

```text
[목표]
텍스트 이미지 생성과 기존 이미지 편집 기능을 제공하는 STDIO MCP 서버 개발

[역할]
당신은 Python MCP 서버와 OpenAI Images API 연동 개발자입니다.

[맥락]
- 사용자는 대화형 클라이언트에서 이미지 생성 또는 편집 도구를 선택해 로컬 파일로 저장하려고 합니다.
- 프로젝트 시작 위치는 저장소의 `hands-on/mcp` 폴더입니다.
- 서버 위치는 `gpt-images/server.py`입니다.
- 기본 실습에서 만든 공용 `.venv`를 그대로 사용합니다.
- 실제 OpenAI API 호출에는 네트워크와 API 키가 필요하며 비용이 발생할 수 있습니다.

[입력]
- 개발 언어: Python 3.11 이상
- MCP SDK: `mcp[cli]>=2.0.0,<3.0.0`
- OpenAI SDK: `openai>=2.45.0,<3.0.0`
- 이미지 모델: `gpt-image-2`
- API 키: `gpt-images/.env`의 `OPENAI_API_KEY` 또는 같은 이름의 환경변수

[처리]
1. 공식 문서와 context7을 사용해 MCP SDK와 OpenAI Images API의 현재 사용법을 확인합니다.
2. `MCPServer`와 STDIO 전송으로 `gpt-image-mcp` 서버를 만듭니다.
3. 다음 기능을 구현합니다.
   - `generate_image`: 텍스트 설명으로 이미지 생성
   - `edit_image`: 이미지 한 장 편집 또는 여러 이미지 합성
   - `images://recent`: 최근 결과 최대 20개 조회
   - `config://server`: 모델명, 저장 위치, 이력 개수 조회
   - 교재용 일러스트, 기술 다이어그램, 사실적인 사진용 프롬프트
4. 결과 이미지는 `gpt-images/images/`에 저장합니다.
5. 작업 이력은 `gpt-images/.history.json`에 최대 100개까지 저장합니다.
6. API 키가 없으면 외부 API를 호출하지 않고 로컬 설정 방법만 안내합니다.
7. 비용이 없는 검증을 먼저 수행합니다.
   - STDIO 연결
   - 도구, 리소스, 프롬프트 목록 조회
   - API 키가 없는 상태의 안내 응답 확인
8. 실제 이미지 생성 테스트는 사용자가 비용과 호출 내용을 확인하고 승인한 경우에만 한 번 수행합니다.

[출력]
- `gpt-images/server.py`
- `gpt-images/requirements.txt`
- `gpt-images/README.md`
- `gpt-images/.gitignore`
- 비용 없는 검증 명령과 실제 확인 결과

[제약조건]
- MUST:
  - STDIO 전송만 사용
  - API 키를 `.env` 또는 환경변수에서만 읽기
  - 이미지 데이터 대신 저장된 파일 경로만 MCP 응답으로 반환
  - 생성 파일과 이력 파일을 Git에서 제외
  - 쓰기와 비용 발생 도구 호출 전에 사용자 승인 확인
- MUST NOT:
  - 사용자에게 API 키를 대화창에 붙여 넣도록 요청
  - API 키를 도구 인자, 소스 코드, 로그 또는 프롬프트에 포함
  - 승인 없이 실제 이미지 생성 또는 편집 API 호출
  - 사용자 MCP 설정을 승인 없이 변경
  - HTTP 또는 SSE 전송 추가

[예시]
API 키가 없을 때:
"API 키가 설정되어 있지 않습니다. gpt-images/.env 또는 OPENAI_API_KEY 환경변수에 직접 설정해 주세요."

실제 호출 승인 전:
"이미지 한 장을 생성하면 OpenAI API 비용이 발생할 수 있습니다. 이 설명으로 한 장을 생성할까요?"
```

원본 프롬프트:
[unicorn-campus/ai-automation](https://github.com/unicorn-campus/ai-automation/blob/main/prompts/4회차/gpt-image-mcp.md)
