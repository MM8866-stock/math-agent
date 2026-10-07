#!/usr/bin/env bash
# Same source for both languages; never installs dependencies or edits generated code.
# 由唯一 proto 源码同时生成 Python 与 Java 的 RPC 代码；不安装依赖，也不手改产物。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONDONTWRITEBYTECODE=1
exec "${RPC_PYTHON:-$ROOT/backend/.venv/bin/python}" "$ROOT/scripts/generate_rpc.py" "$@"
