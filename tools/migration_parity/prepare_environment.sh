#!/usr/bin/env bash
# 项目职责：准备迁移对照测试所需的运行环境。

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
PY="${PARITY_PYTHON:-}"
if [[ -z "$PY" && -x "$HOME/.local/bin/penv" ]]; then
  PY="$("$HOME/.local/bin/penv" --path)"
fi
[[ -n "$PY" ]] || { echo "请设置 PARITY_PYTHON（Python >=3.11）" >&2; exit 2; }
cd "$ROOT"
exec "$PY" -S -m tools.migration_parity.environment "$@"
