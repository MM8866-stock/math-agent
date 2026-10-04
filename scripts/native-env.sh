#!/usr/bin/env bash
# 原生（非容器）开发环境入口：doctor 体检、init-env 初始化、bootstrap 装依赖。
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"

# shellcheck source=lib/python-resolve.sh
source "${ROOT_DIR}/scripts/lib/python-resolve.sh"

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

if ! PYTHON_BIN="$(resolve_python)"; then
  python_requirement_hint
  exit 127
fi

if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  echo "MATH_AGENT_PYTHON 指定的 ${PYTHON_BIN} 不可执行。" >&2
  exit 127
fi

if ! python_meets_minimum "${PYTHON_BIN}"; then
  echo "${PYTHON_BIN} 是 Python $(python_major_minor "${PYTHON_BIN}")，低于最低要求 ${MINIMUM_PYTHON}。" >&2
  exit 126
fi

# 让 doctor 检查的解释器与真正运行 native_dev.py 的解释器一致。
export MATH_AGENT_PYTHON="${PYTHON_BIN}"

exec "${PYTHON_BIN}" "${ROOT_DIR}/scripts/native_dev.py" "${command_name}" --root "${ROOT_DIR}"
