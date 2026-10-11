#!/usr/bin/env bash
# view/start.sh — 启动可解释性面板
# 前置条件: .venv 已创建且依赖已安装 (见 install_runtime.sh 输出的指引)
# 用法: bash start.sh [--port 8501] [--host 0.0.0.0]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

PORT="${PORT:-8501}"
HOST="${HOST:-0.0.0.0}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --host) HOST="$2"; shift 2 ;;
    *) shift ;;
  esac
done

# 前置检查: .venv 必须已存在
if [[ ! -x "$HERE/.venv/bin/streamlit" ]]; then
  echo "[view] 错误: .venv 未就绪 (找不到 .venv/bin/streamlit)" >&2
  echo "[view] 请先手动创建环境:" >&2
  echo "  cd $HERE" >&2
  echo "  uv venv .venv --python 3.11" >&2
  echo "  uv pip install -p .venv -r pyproject.toml" >&2
  exit 1
fi

echo "[view] 启动 Streamlit (${HOST}:${PORT})..."
exec "$HERE/.venv/bin/streamlit" run app.py \
  --server.port "$PORT" \
  --server.address "$HOST" \
  --server.headless true \
  --browser.gatherUsageStats false
