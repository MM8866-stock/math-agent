#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
PYTHON_BIN="${MATH_AGENT_PYTHON:-python3.14}"

usage() {
  echo "用法: $0 {doctor|init-env|bootstrap}" >&2
}

command_name="${1-}"
case "${command_name}" in
  doctor|init-env|bootstrap)
    ;;
  *)
    usage
    exit 64
    ;;
esac

if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  echo "未找到 Python 3.14；请先完成共享工具链安装。" >&2
  exit 127
fi

version="$(${PYTHON_BIN} -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [[ "${version}" != "3.14" ]]; then
  echo "当前 Python 不是 3.14。" >&2
  exit 126
fi

exec "${PYTHON_BIN}" "${ROOT_DIR}/scripts/native_dev.py" "${command_name}" --root "${ROOT_DIR}"
