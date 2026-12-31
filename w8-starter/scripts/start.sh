#!/bin/sh
# Một image dùng cho app và mock-jira. SERVICE_ROLE quyết định tiến trình,
# tránh chạy nhầm app khi Railway CLI deploy thư mục w8-starter làm gốc.
set -eu
if [ "${SERVICE_ROLE:-app}" = "mock-jira" ]; then
  exec python -m uvicorn app.mock_jira:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8001}"
fi
exec python -m uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}"
