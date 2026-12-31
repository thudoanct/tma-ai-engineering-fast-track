# Image staging Tuần 8: API chính (app) — mock Jira dùng cùng image,
# đổi lệnh chạy trong docker-compose.yml. Secret chỉ truyền qua
# biến môi trường lúc chạy, không nướng vào image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY prompts ./prompts
COPY data ./data
COPY scripts ./scripts

RUN useradd --create-home appuser && mkdir -p /app/data-store \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --retries=5 \
    CMD python -c "import os,urllib.request; h='[::1]' if os.getenv('HOST')=='::' else '127.0.0.1'; urllib.request.urlopen(f'http://{h}:{os.getenv(\"PORT\",\"8000\")}/health', timeout=3)"

# Railway cấp cổng qua biến PORT; SERVICE_ROLE=mock-jira chạy mock,
# còn lại chạy app. Compose/local không đặt PORT thì app 8000.
CMD ["sh", "scripts/start.sh"]
