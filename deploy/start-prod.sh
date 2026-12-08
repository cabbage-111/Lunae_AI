#!/bin/bash
# 生产环境启动后端（多用户 / account 模式）
# 前置条件：PostgreSQL 与 Redis 已启动，server/.env 里 AUTH_MODE=account
# 用法：bash deploy/start-prod.sh

set -euo pipefail

SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../server" && pwd)"
cd "$SERVER_DIR"

# 安全检查：生产多用户模式绝不能被 auto-login 覆盖
AUTH_MODE_VALUE="$(grep -E '^AUTH_MODE=' .env 2>/dev/null | cut -d= -f2 | tr -d '[:space:]' || true)"
if [ "$AUTH_MODE_VALUE" = "local" ]; then
    echo "拒绝启动：server/.env 里 AUTH_MODE=local，所有用户会被合并成同一个账号。"
    echo "请改为 AUTH_MODE=account 后重试。"
    exit 1
fi

echo "AUTH_MODE=${AUTH_MODE_VALUE:-account}（未设置时为 account）"
echo "启动 FastAPI @ 0.0.0.0:3001 ..."

# 不带 --reload，生产环境不要热重载
exec uv run uvicorn main:api --host 0.0.0.0 --port 3001 --workers 2
