# 인가 서버(auth), MCP 서버(mcp), 호스트앱(host)이 함께 쓰는 이미지
# 소스는 compose에서 폴더째 연결하므로, 코드를 고친 뒤에는 컨테이너만 다시 시작하면 됨
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
