# shellcheck shell=bash
# 共享的宿主 Python 解析逻辑，由 native-env.sh / dev-services.sh source。
#
# 口径：最低要求 Python 3.12；3.14 只是推荐基线（CI 与 .python-version 用它），
# 本机不要求与基线一致。显式设置 MATH_AGENT_PYTHON 时以它为准，不再猜测。

MINIMUM_PYTHON="${MINIMUM_PYTHON:-3.12}"
RECOMMENDED_PYTHON="${RECOMMENDED_PYTHON:-3.14}"
# 先按推荐基线向下找，再动态发现 PATH 中的 python3.X；python3 兜底覆盖 pyenv/conda 等环境。
PYTHON_CANDIDATES="${PYTHON_CANDIDATES:-python3.14 python3.13 python3.12 python3}"

python_major_minor() {
  "$1" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null
}

# 用 Python 自己做版本比较，避免在 shell 里手写版本号排序。
python_meets_minimum() {
  "$1" -c "import sys; sys.exit(0 if sys.version_info[:2] >= tuple(int(p) for p in '${MINIMUM_PYTHON}'.split('.')) else 1)" \
    >/dev/null 2>&1
}

# 成功时把解释器名字打到 stdout；失败返回非 0，由调用方决定怎么报错。
try_python_candidate() {
  local candidate="$1"
  command -v "${candidate}" >/dev/null 2>&1 || return 1
  python_meets_minimum "${candidate}" || return 1
  printf '%s' "${candidate}"
}

resolve_python() {
  local candidate
  if [[ -n "${MATH_AGENT_PYTHON:-}" ]]; then
    printf '%s' "${MATH_AGENT_PYTHON}"
    return 0
  fi
  for candidate in ${PYTHON_CANDIDATES}; do
    if try_python_candidate "${candidate}"; then
      return 0
    fi
  done
  while IFS= read -r candidate; do
    [[ "${candidate}" =~ ^python3\.[0-9]+$ ]] || continue
    if try_python_candidate "${candidate}"; then
      return 0
    fi
  done < <(compgen -c)
  return 1
}

python_requirement_hint() {
  echo "未找到 Python ${MINIMUM_PYTHON} 或更高版本（固定候选：${PYTHON_CANDIDATES}，并动态查找 PATH 中的 python3.X）。" >&2
  echo "解释器不在 PATH 或名字不同时，用 MATH_AGENT_PYTHON 显式指定，例如 MATH_AGENT_PYTHON=python3.13。" >&2
}
