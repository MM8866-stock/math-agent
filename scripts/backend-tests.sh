#!/usr/bin/env bash
# 后端三级分层回归统一入口（单一事实源：backend/tests/tier_router.py）。
#
# 用法：
#   ./scripts/backend-tests.sh l1                  # 第一层：日常快检（变更关联文件或 unit 纯单测）
#   ./scripts/backend-tests.sh l2                  # 第二层：合入核心门禁（unit+db，按变更动态追加专项/升级 L3）
#   ./scripts/backend-tests.sh l3                  # 第三层：全量兜底验收（完整四层 + 收集/实跑完整性核对）
#   ./scripts/backend-tests.sh auto --git-base main
#   ./scripts/backend-tests.sh l2 --dry-run        # 仅打印路由计划与拟执行命令，不实际运行
#   ./scripts/backend-tests.sh report              # 刷新本地全量历史并显示最新结果

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
BACKEND_DIR="${REPO_ROOT}/backend"

if [[ -x "${BACKEND_DIR}/.venv/bin/python" ]]; then
  PYTHON_BIN="${BACKEND_DIR}/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "未找到可用的 Python 解释器（期望 backend/.venv/bin/python 或 python3）" >&2
  exit 1
fi

TIER="l1"
GIT_BASE=""
INCLUDE_WT=1
DRY_RUN=0
declare -a CHANGED_FILES=()
declare -a EXTRA_PYTEST_ARGS=()

if [[ $# -gt 0 ]]; then
  case "$1" in
    report)
      exec "${PYTHON_BIN}" -B "${SCRIPT_DIR}/backend_test_report.py"
      ;;
    l1|l2|l3|auto)
      TIER="$1"
      shift
      ;;
  esac
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --git-base)
      GIT_BASE="${2:?--git-base requires a git ref}"
      shift 2
      ;;
    --no-working-tree)
      INCLUDE_WT=0
      shift
      ;;
    --changed-file)
      CHANGED_FILES+=("${2:?--changed-file requires a path}")
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --)
      shift
      EXTRA_PYTEST_ARGS+=("$@")
      break
      ;;
    -h|--help)
      sed -n '2,10p' "$0"
      exit 0
      ;;
    *)
      EXTRA_PYTEST_ARGS+=("$1")
      shift
      ;;
  esac
done

declare -a ROUTER_ARGS=(-m tests.tier_router --tier "${TIER}" --repo-root "${REPO_ROOT}")
if [[ -n "${GIT_BASE}" ]]; then
  ROUTER_ARGS+=(--git-base "${GIT_BASE}")
fi
if [[ "${INCLUDE_WT}" -eq 1 && "${#CHANGED_FILES[@]}" -eq 0 ]]; then
  ROUTER_ARGS+=(--include-working-tree)
fi
if [[ "${#CHANGED_FILES[@]}" -gt 0 ]]; then
  ROUTER_ARGS+=(--changed-files "${CHANGED_FILES[@]}")
fi

PLAN_JSON="$(cd "${BACKEND_DIR}" && PYTHONPATH="${BACKEND_DIR}" "${PYTHON_BIN}" "${ROUTER_ARGS[@]}")"

eval "$(
  "${PYTHON_BIN}" - <<'PY' "${PLAN_JSON}"
import json, shlex, sys
plan = json.loads(sys.argv[1])
print(f"EFFECTIVE_TIER={shlex.quote(str(plan['effective_tier']))}")
print(f"RUN_BACKEND={'1' if plan['run_backend'] else '0'}")
print(f"REQUIRE_VERIFY={'1' if plan['require_completeness_verify'] else '0'}")
print(f"MARK_EXPR={shlex.quote(str(plan['pytest_mark_expr']))}")
print("TARGETED_FILES=(" + " ".join(shlex.quote(f) for f in plan['targeted_files']) + ")")
print(f"ESCALATIONS={shlex.quote(', '.join(plan['escalation_reasons']))}")
print(f"TRIGGERS={shlex.quote(', '.join(plan['trigger_reasons']))}")
PY
)"

echo "[backend-tests] requested=${TIER} effective=${EFFECTIVE_TIER} triggers=${TRIGGERS:-none}"
if [[ -n "${ESCALATIONS}" ]]; then
  echo "[backend-tests] escalated_to_l3: ${ESCALATIONS}"
fi

if [[ "${RUN_BACKEND}" -eq 0 ]]; then
  echo "[backend-tests] 仅涉及非后端路径，跳过后端测试。"
  exit 0
fi

declare -a PYTEST_CMD=("${PYTHON_BIN}" -B -m pytest -q -p no:cacheprovider)
if [[ "${EFFECTIVE_TIER}" == "l1" ]]; then
  PYTEST_CMD+=(-x)
fi
if [[ "${#TARGETED_FILES[@]}" -gt 0 ]]; then
  PYTEST_CMD+=("${TARGETED_FILES[@]}")
else
  if [[ -n "${MARK_EXPR}" ]]; then
    PYTEST_CMD+=(-m "${MARK_EXPR}")
  fi
  PYTEST_CMD+=(tests)
fi
if [[ "${#EXTRA_PYTEST_ARGS[@]}" -gt 0 ]]; then
  PYTEST_CMD+=("${EXTRA_PYTEST_ARGS[@]}")
fi

if [[ "${DRY_RUN}" -eq 1 ]]; then
  printf '[backend-tests] dry-run command:'
  printf ' %q' "${PYTEST_CMD[@]}"
  printf '\n'
  if [[ "${REQUIRE_VERIFY}" -eq 1 ]]; then
    echo "[backend-tests] dry-run completeness-verify: enabled (tests.shard_plan --verify)"
  fi
  exit 0
fi

cd "${BACKEND_DIR}"
if [[ "${REQUIRE_VERIFY}" -eq 1 ]]; then
  REPORT_SCRIPT="${SCRIPT_DIR}/backend_test_report.py"
  VERIFY_DIR="$("${PYTHON_BIN}" -B "${REPORT_SCRIPT}" start)"
  echo "[backend-tests] ${VERIFY_DIR}"
  # 收集失败、pytest 非零退出或正常完成都写入本次报告。
  finish_report() {
    local test_rc=$? report_rc=0
    "${PYTHON_BIN}" -B "${REPORT_SCRIPT}" finish "${VERIFY_DIR}" --exit-code "${test_rc}" || report_rc=$?
    if [[ "${test_rc}" -ne 0 ]]; then
      exit "${test_rc}"
    fi
    exit "${report_rc}"
  }
  trap finish_report EXIT
  MA_COLLECTION_OUT="${VERIFY_DIR}/collection.json" \
    "${PYTHON_BIN}" -B -m pytest --collect-only -q -p no:cacheprovider -p tests.shard_plan tests >/dev/null
  "${PYTEST_CMD[@]}" --junitxml="${VERIFY_DIR}/junit.xml"
  exit 0
fi

exec "${PYTEST_CMD[@]}"
