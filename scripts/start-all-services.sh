#!/usr/bin/env bash
# Manage the native development stack: Docker db/redis plus API, Celery and Next.js.
set -euo pipefail

umask 077

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"

default_lock_root() {
  local common_dir=""
  if common_dir="$(git -C "${ROOT_DIR}" rev-parse --git-common-dir 2>/dev/null)"; then
    if [[ "${common_dir}" != /* ]]; then
      common_dir="${ROOT_DIR}/${common_dir}"
    fi
    if common_dir="$(cd -- "${common_dir}" 2>/dev/null && pwd -P)"; then
      printf '%s/math-agent-runtime-locks' "${common_dir}"
      return
    fi
  fi
  printf '%s/.runtime/locks' "${ROOT_DIR}"
}

RUNTIME_DIR="${MATH_AGENT_RUNTIME_DIR:-${ROOT_DIR}/.runtime}"
PID_DIR="${RUNTIME_DIR}/pids"
LOG_DIR="${RUNTIME_DIR}/logs"
LOCK_ROOT="${MATH_AGENT_APP_LOCK_DIR:-$(default_lock_root)}"
OPERATION_LOCK="${LOCK_ROOT}/start-all.operation.lock"
CELERY_LOCK="${LOCK_ROOT}/celery-beat.lock"
BACKEND_DIR="${MATH_AGENT_BACKEND_DIR:-${ROOT_DIR}/backend}"
FRONTEND_DIR="${MATH_AGENT_FRONTEND_DIR:-${ROOT_DIR}/frontend}"
VENV_PYTHON="${MATH_AGENT_VENV_PYTHON:-${BACKEND_DIR}/.venv/bin/python}"
VENV_CELERY="${MATH_AGENT_VENV_CELERY:-${BACKEND_DIR}/.venv/bin/celery}"
DEV_SERVICES_SCRIPT="${MATH_AGENT_DEV_SERVICES_SCRIPT:-${ROOT_DIR}/scripts/dev-services.sh}"

API_HOST="${MATH_AGENT_API_HOST:-127.0.0.1}"
API_PORT="${MATH_AGENT_API_PORT:-8000}"
FRONTEND_HOST="${MATH_AGENT_FRONTEND_HOST:-127.0.0.1}"
FRONTEND_PORT="${MATH_AGENT_FRONTEND_PORT:-3000}"
HEALTH_TIMEOUT_SECONDS="${MATH_AGENT_APP_HEALTH_TIMEOUT_SECONDS:-60}"
HEALTH_POLL_SECONDS="${MATH_AGENT_APP_HEALTH_POLL_SECONDS:-1}"
SKIP_INFRA=0
SKIP_MIGRATE=0
SKIP_FRONTEND=0
STARTED_SERVICES=""
LAST_PROCESS_STARTED=0
MANAGED_PID=""
MANAGED_PGID=""
MANAGED_SIGNATURE=""
OPERATION_LOCK_HELD=0

usage() {
  cat >&2 <<'EOF'
用法: ./scripts/start-all-services.sh <command> [options]

命令:
  start     启动基础设施与全部应用进程
  stop      停止由本脚本托管的应用进程（默认不停基础设施）
  restart   先 stop 再 start
  status    查看基础设施与应用进程状态
  logs      跟踪日志；可选 api|celery|frontend|all（默认 all）

start 选项:
  --skip-infra      不启动 db/redis，但仍执行原生环境 doctor
  --skip-migrate    跳过 alembic upgrade head
  --skip-frontend   不启动 Next.js

stop 选项:
  --stop-infra      同时停止 db/redis

环境变量:
  MATH_AGENT_RUNTIME_DIR                 运行时目录（默认 <repo>/.runtime）
  MATH_AGENT_APP_LOCK_DIR                共享应用锁目录（默认 Git common dir）
  MATH_AGENT_API_HOST / MATH_AGENT_API_PORT
  MATH_AGENT_FRONTEND_HOST / MATH_AGENT_FRONTEND_PORT
  BACKEND_INTERNAL_URL                   Next.js server 访问后端的显式地址
  MATH_AGENT_APP_HEALTH_TIMEOUT_SECONDS  健康检查超时（默认 60）
EOF
}

ensure_runtime_dirs() {
  mkdir -p -- "${PID_DIR}" "${LOG_DIR}"
  chmod 700 "${RUNTIME_DIR}" "${PID_DIR}" "${LOG_DIR}" 2>/dev/null || true
  if [[ -L "${LOCK_ROOT}" ]]; then
    echo "应用锁目录不能是符号链接: ${LOCK_ROOT}" >&2
    return 1
  fi
  if [[ -e "${LOCK_ROOT}" && ! -d "${LOCK_ROOT}" ]]; then
    echo "应用锁路径不是目录: ${LOCK_ROOT}" >&2
    return 1
  fi
  mkdir -p -- "${LOCK_ROOT}" || return
  if [[ -L "${LOCK_ROOT}" || ! -d "${LOCK_ROOT}" ]]; then
    echo "应用锁目录创建后校验失败: ${LOCK_ROOT}" >&2
    return 1
  fi
  chmod 700 "${LOCK_ROOT}" || return
}

prepend_node24_path() {
  local node_prefix=""
  if command -v brew >/dev/null 2>&1; then
    node_prefix="$(brew --prefix node@24 2>/dev/null || true)"
  fi
  if [[ -n "${node_prefix}" && -x "${node_prefix}/bin/node" ]]; then
    export PATH="${node_prefix}/bin:${PATH}"
  fi
}

require_backend_venv() {
  if [[ ! -x "${VENV_PYTHON}" ]]; then
    echo "未找到 backend/.venv；请先执行 ./scripts/dev-services.sh bootstrap。" >&2
    return 1
  fi
  if [[ ! -x "${VENV_CELERY}" ]]; then
    echo "backend/.venv 缺少 celery；请重新执行 ./scripts/dev-services.sh bootstrap。" >&2
    return 1
  fi
}

require_backend_env() {
  if [[ ! -f "${BACKEND_DIR}/.env" ]]; then
    echo "未找到 backend/.env；请先执行 ./scripts/dev-services.sh init-env。" >&2
    return 1
  fi
}

validate_health_settings() {
  if [[ ! "${HEALTH_TIMEOUT_SECONDS}" =~ ^[0-9]+$ ]] || (( HEALTH_TIMEOUT_SECONDS < 1 )); then
    echo "MATH_AGENT_APP_HEALTH_TIMEOUT_SECONDS 必须是正整数。" >&2
    return 64
  fi
  if [[ ! "${HEALTH_POLL_SECONDS}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
    echo "MATH_AGENT_APP_HEALTH_POLL_SECONDS 必须是非负数。" >&2
    return 64
  fi
}

pid_file_for() {
  printf '%s/%s.pid' "${PID_DIR}" "$1"
}

log_file_for() {
  printf '%s/%s.log' "${LOG_DIR}" "$1"
}

signature_for() {
  case "$1" in
    api) printf '%s' 'app.main:app' ;;
    celery) printf '%s' 'app.tasks.celery_app' ;;
    frontend) printf '%s' 'npm run dev' ;;
    *) printf '%s' "$1" ;;
  esac
}

write_process_record() {
  local service_name=$1
  local process_id=$2
  local process_group_id=$3
  local signature=$4
  local pid_file
  local temporary_file
  pid_file="$(pid_file_for "${service_name}")"
  temporary_file="${pid_file}.tmp.$$"
  printf '%s\t%s\t%s\n' "${process_id}" "${process_group_id}" "${signature}" >"${temporary_file}"
  chmod 600 "${temporary_file}"
  mv -f -- "${temporary_file}" "${pid_file}"
}

read_process_record_path() {
  local record_path=$1
  MANAGED_PID=""
  MANAGED_PGID=""
  MANAGED_SIGNATURE=""
  if [[ ! -f "${record_path}" || -L "${record_path}" ]]; then
    return 1
  fi
  IFS=$'\t' read -r MANAGED_PID MANAGED_PGID MANAGED_SIGNATURE <"${record_path}" || return 1
  if [[ ! "${MANAGED_PID}" =~ ^[0-9]+$ || ! "${MANAGED_PGID}" =~ ^[0-9]+$ || -z "${MANAGED_SIGNATURE}" ]]; then
    return 1
  fi
}

read_process_record() {
  read_process_record_path "$(pid_file_for "$1")"
}

process_command() {
  ps -o command= -p "$1" 2>/dev/null || true
}

process_pgid() {
  ps -o pgid= -p "$1" 2>/dev/null | tr -d '[:space:]'
}

record_matches_process() {
  local process_id=$1
  local process_group_id=$2
  local signature=$3
  local actual_group
  local command_line
  kill -0 "${process_id}" 2>/dev/null || return 1
  actual_group="$(process_pgid "${process_id}")"
  [[ "${actual_group}" == "${process_group_id}" && "${process_group_id}" == "${process_id}" ]] || return 1
  command_line="$(process_command "${process_id}")"
  [[ -n "${command_line}" && "${command_line}" == *"${signature}"* ]]
}

service_is_managed_running() {
  local service_name=$1
  read_process_record "${service_name}" || return 1
  record_matches_process "${MANAGED_PID}" "${MANAGED_PGID}" "${MANAGED_SIGNATURE}"
}

clear_stale_record() {
  local service_name=$1
  local pid_file
  pid_file="$(pid_file_for "${service_name}")"
  if [[ ! -e "${pid_file}" ]]; then
    return 0
  fi
  if service_is_managed_running "${service_name}"; then
    return 1
  fi
  rm -f -- "${pid_file}"
  return 0
}

process_group_alive() {
  kill -0 -- "-$1" 2>/dev/null
}

signal_process_tree() {
  local process_id=$1
  local process_group_id=$2
  local signal_name=$3
  if kill -s "${signal_name}" -- "-${process_group_id}" 2>/dev/null; then
    return 0
  fi
  "${VENV_PYTHON}" - "${process_id}" "${signal_name}" <<'PY'
import os
import signal
import subprocess
import sys

root = int(sys.argv[1])
signum = getattr(signal, "SIG" + sys.argv[2])
result = subprocess.run(
    ["ps", "-axo", "pid=,ppid="],
    check=False,
    capture_output=True,
    text=True,
)
children = {}
for line in result.stdout.splitlines():
    try:
        pid, ppid = (int(value) for value in line.split())
    except (TypeError, ValueError):
        continue
    children.setdefault(ppid, []).append(pid)

ordered = []
stack = [root]
while stack:
    parent = stack.pop()
    for child in children.get(parent, ()):
        ordered.append(child)
        stack.append(child)
for pid in reversed(ordered):
    try:
        os.kill(pid, signum)
    except (ProcessLookupError, PermissionError):
        pass
try:
    os.kill(root, signum)
except (ProcessLookupError, PermissionError):
    pass
PY
}

wait_for_process_identity() {
  local process_id=$1
  local signature=$2
  local attempt=0
  while (( attempt < 100 )); do
    if record_matches_process "${process_id}" "${process_id}" "${signature}"; then
      return 0
    fi
    if ! kill -0 "${process_id}" 2>/dev/null; then
      return 1
    fi
    attempt=$((attempt + 1))
    sleep 0.02
  done
  return 1
}

start_managed_process() {
  local service_name=$1
  local work_dir=$2
  local signature=$3
  shift 3
  local log_file
  local process_id
  LAST_PROCESS_STARTED=0
  log_file="$(log_file_for "${service_name}")"

  if service_is_managed_running "${service_name}"; then
    echo "[skip] ${service_name} 已在运行 (pid ${MANAGED_PID})"
    return 0
  fi
  clear_stale_record "${service_name}" || true
  : >"${log_file}"
  chmod 600 "${log_file}"

  (
    cd -- "${work_dir}"
    nohup "${VENV_PYTHON}" -c \
      'import os,sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \
      "$@" >>"${log_file}" 2>&1 &
    process_id=$!
    if ! wait_for_process_identity "${process_id}" "${signature}"; then
      kill -TERM "${process_id}" 2>/dev/null || true
      wait "${process_id}" 2>/dev/null || true
      return 1
    fi
    write_process_record "${service_name}" "${process_id}" "${process_id}" "${signature}"
  ) || {
    echo "${service_name} 启动后未形成可验证的独立进程组。" >&2
    tail -n 40 -- "${log_file}" >&2 || true
    return 1
  }

  LAST_PROCESS_STARTED=1
  STARTED_SERVICES="${service_name} ${STARTED_SERVICES}"
  read_process_record "${service_name}"
  echo "[start] ${service_name} (pid ${MANAGED_PID}, pgid ${MANAGED_PGID}) -> ${log_file}"
}

safe_remove_lock_dir() {
  local lock_dir=$1
  if [[ -d "${lock_dir}" && ! -L "${lock_dir}" ]]; then
    rm -f -- "${lock_dir}/owner" "${lock_dir}/starter"
    rmdir -- "${lock_dir}" 2>/dev/null || true
  fi
}

acquire_operation_lock() {
  ensure_runtime_dirs
  if mkdir -- "${OPERATION_LOCK}" 2>/dev/null; then
    chmod 700 "${OPERATION_LOCK}"
    printf '%s\n' "$$" >"${OPERATION_LOCK}/pid"
    chmod 600 "${OPERATION_LOCK}/pid"
    OPERATION_LOCK_HELD=1
    return 0
  fi
  if [[ -L "${OPERATION_LOCK}" ]]; then
    echo "运行锁路径不能是符号链接。" >&2
    return 1
  fi
  local owner=""
  if [[ -f "${OPERATION_LOCK}/pid" ]]; then
    owner="$(tr -d '[:space:]' <"${OPERATION_LOCK}/pid" || true)"
  fi
  if [[ "${owner}" =~ ^[0-9]+$ ]] && kill -0 "${owner}" 2>/dev/null; then
    echo "另一个 start-all-services 操作正在运行 (pid ${owner})。" >&2
    return 1
  fi
  rm -f -- "${OPERATION_LOCK}/pid" 2>/dev/null || true
  rmdir -- "${OPERATION_LOCK}" 2>/dev/null || true
  mkdir -- "${OPERATION_LOCK}" || return 1
  chmod 700 "${OPERATION_LOCK}"
  printf '%s\n' "$$" >"${OPERATION_LOCK}/pid"
  chmod 600 "${OPERATION_LOCK}/pid"
  OPERATION_LOCK_HELD=1
}

release_operation_lock() {
  if (( OPERATION_LOCK_HELD )); then
    rm -f -- "${OPERATION_LOCK}/pid" 2>/dev/null || true
    rmdir -- "${OPERATION_LOCK}" 2>/dev/null || true
    OPERATION_LOCK_HELD=0
  fi
}

claim_celery_lock() {
  ensure_runtime_dirs
  if [[ -L "${CELERY_LOCK}" ]]; then
    echo "Celery beat 锁路径不能是符号链接。" >&2
    return 1
  fi
  if [[ -f "${CELERY_LOCK}/owner" ]] && read_process_record_path "${CELERY_LOCK}/owner"; then
    if record_matches_process "${MANAGED_PID}" "${MANAGED_PGID}" "${MANAGED_SIGNATURE}"; then
      if service_is_managed_running celery && [[ "${MANAGED_PID}" == "$(awk -F $'\t' '{print $1}' "${CELERY_LOCK}/owner")" ]]; then
        return 0
      fi
      echo "已有另一个 Celery worker+beat 占用全局锁 (pid ${MANAGED_PID})。" >&2
      return 1
    fi
  fi
  if [[ -f "${CELERY_LOCK}/starter" ]]; then
    local starter=""
    starter="$(tr -d '[:space:]' <"${CELERY_LOCK}/starter" || true)"
    if [[ "${starter}" =~ ^[0-9]+$ ]] && kill -0 "${starter}" 2>/dev/null; then
      echo "另一个 Celery worker+beat 正在启动 (pid ${starter})。" >&2
      return 1
    fi
  fi
  safe_remove_lock_dir "${CELERY_LOCK}"
  mkdir -- "${CELERY_LOCK}" || return 1
  chmod 700 "${CELERY_LOCK}"
  printf '%s\n' "$$" >"${CELERY_LOCK}/starter"
  chmod 600 "${CELERY_LOCK}/starter"
}

publish_celery_lock() {
  local temporary_owner
  if ! service_is_managed_running celery; then
    return 1
  fi
  temporary_owner="${CELERY_LOCK}/owner.tmp.$$"
  printf '%s\t%s\t%s\n' "${MANAGED_PID}" "${MANAGED_PGID}" "${MANAGED_SIGNATURE}" >"${temporary_owner}"
  chmod 600 "${temporary_owner}"
  mv -f -- "${temporary_owner}" "${CELERY_LOCK}/owner"
  rm -f -- "${CELERY_LOCK}/starter"
}

release_celery_lock_for_pid() {
  local stopped_pid=$1
  if [[ -f "${CELERY_LOCK}/owner" ]] && read_process_record_path "${CELERY_LOCK}/owner"; then
    if [[ "${MANAGED_PID}" != "${stopped_pid}" ]]; then
      return 0
    fi
  fi
  safe_remove_lock_dir "${CELERY_LOCK}"
}

stop_managed_process() {
  local service_name=$1
  local pid_file
  local process_id
  local process_group_id
  pid_file="$(pid_file_for "${service_name}")"
  if ! read_process_record "${service_name}"; then
    rm -f -- "${pid_file}"
    echo "[stop] ${service_name}: 无有效托管记录"
    return 0
  fi
  process_id=${MANAGED_PID}
  process_group_id=${MANAGED_PGID}
  if ! record_matches_process "${process_id}" "${process_group_id}" "${MANAGED_SIGNATURE}"; then
    rm -f -- "${pid_file}"
    echo "[refuse] ${service_name}: PID/PGID/命令特征不匹配，未向该进程发送信号。" >&2
    return 1
  fi

  signal_process_tree "${process_id}" "${process_group_id}" TERM || true
  local started_at=${SECONDS}
  while process_group_alive "${process_group_id}"; do
    if (( SECONDS - started_at >= 10 )); then
      signal_process_tree "${process_id}" "${process_group_id}" KILL || true
      break
    fi
    sleep 0.2
  done
  started_at=${SECONDS}
  while process_group_alive "${process_group_id}"; do
    if (( SECONDS - started_at >= 2 )); then
      echo "${service_name} 进程组 ${process_group_id} 未能完全退出，保留托管记录。" >&2
      return 1
    fi
    sleep 0.1
  done
  rm -f -- "${pid_file}"
  if [[ "${service_name}" == "celery" ]]; then
    release_celery_lock_for_pid "${process_id}"
  fi
  echo "[stop] ${service_name} (was pid ${process_id}, pgid ${process_group_id})"
}

is_port_listening() {
  local probe_host
  probe_host="$(probe_host_for "$1")"
  "${VENV_PYTHON}" - "${probe_host}" "$2" <<'PY'
import socket
import sys

try:
    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=1.0):
        raise SystemExit(0)
except OSError:
    raise SystemExit(1)
PY
}

wait_for_port() {
  local label=$1
  local host=$2
  local port=$3
  local started_at=${SECONDS}
  while ! is_port_listening "${host}" "${port}"; do
    if (( SECONDS - started_at >= HEALTH_TIMEOUT_SECONDS )); then
      echo "${label} 未在 ${HEALTH_TIMEOUT_SECONDS}s 内监听 ${host}:${port}。" >&2
      tail -n 40 -- "$(log_file_for "${label}")" >&2 || true
      return 1
    fi
    sleep "${HEALTH_POLL_SECONDS}"
  done
}

wait_for_http() {
  local label=$1
  local url=$2
  local started_at=${SECONDS}
  while ! curl --silent --show-error --fail --max-time 2 "${url}" >/dev/null 2>&1; do
    if (( SECONDS - started_at >= HEALTH_TIMEOUT_SECONDS )); then
      echo "${label} 健康检查失败: ${url}" >&2
      tail -n 40 -- "$(log_file_for "${label}")" >&2 || true
      return 1
    fi
    sleep "${HEALTH_POLL_SECONDS}"
  done
}

wait_for_celery() {
  local started_at=${SECONDS}
  while true; do
    if service_is_managed_running celery \
      && grep -Eq 'celery@[^[:space:]]+[[:space:]]+ready\.' "$(log_file_for celery)" 2>/dev/null; then
      return 0
    fi
    if read_process_record celery \
      && ! record_matches_process "${MANAGED_PID}" "${MANAGED_PGID}" "${MANAGED_SIGNATURE}"; then
      echo "Celery worker 在就绪前退出或进程身份已变化。" >&2
      tail -n 40 -- "$(log_file_for celery)" >&2 || true
      return 1
    fi
    if (( SECONDS - started_at >= HEALTH_TIMEOUT_SECONDS )); then
      echo "Celery worker 未在 ${HEALTH_TIMEOUT_SECONDS}s 内记录启动就绪状态。" >&2
      tail -n 40 -- "$(log_file_for celery)" >&2 || true
      return 1
    fi
    sleep "${HEALTH_POLL_SECONDS}"
  done
}

is_loopback_host() {
  local host
  host="$(bind_host_for "$1")"
  case "${host}" in
    127.0.0.1|localhost|::1) return 0 ;;
    *) return 1 ;;
  esac
}

bind_host_for() {
  local host=$1
  if [[ "${host}" == \[*\] ]]; then
    host="${host#\[}"
    host="${host%\]}"
  fi
  printf '%s' "${host}"
}

probe_host_for() {
  local host
  host="$(bind_host_for "$1")"
  case "${host}" in
    0.0.0.0) host=127.0.0.1 ;;
    ::) host=::1 ;;
  esac
  printf '%s' "${host}"
}

http_url_for() {
  local host
  local port=$2
  local path=${3-}
  host="$(probe_host_for "$1")"
  if [[ "${host}" == *:* ]]; then
    host="[${host}]"
  fi
  printf 'http://%s:%s%s' "${host}" "${port}" "${path}"
}

validate_api_binding() {
  local api_exposed=0
  local frontend_exposed=0
  if ! is_loopback_host "${API_HOST}"; then
    api_exposed=1
  fi
  if (( ! SKIP_FRONTEND )) && ! is_loopback_host "${FRONTEND_HOST}"; then
    frontend_exposed=1
  fi
  if (( ! api_exposed && ! frontend_exposed )); then
    return 0
  fi
  local bypass
  if ! bypass="$(cd -- "${BACKEND_DIR}" && "${VENV_PYTHON}" -c \
    'from app.config import settings; print("1" if settings.AUTH_BYPASS_FOR_TEST == "1" else "0")')"; then
    echo "无法验证 AUTH_BYPASS_FOR_TEST，拒绝非回环 API 绑定。" >&2
    return 1
  fi
  if [[ "${bypass}" == "1" ]]; then
    if (( api_exposed )); then
      echo "AUTH_BYPASS_FOR_TEST=1 时禁止把 API 绑定到非回环地址 ${API_HOST}。" >&2
    else
      echo "AUTH_BYPASS_FOR_TEST=1 时禁止把前端绑定到非回环地址 ${FRONTEND_HOST}；同源 API rewrite 会暴露后端。" >&2
    fi
    return 1
  fi
}

backend_internal_url() {
  if [[ -n "${BACKEND_INTERNAL_URL:-}" ]]; then
    printf '%s' "${BACKEND_INTERNAL_URL%/}"
    return
  fi
  http_url_for "${API_HOST}" "${API_PORT}"
}

run_migrate() {
  echo "[migrate] alembic upgrade head"
  (
    cd -- "${BACKEND_DIR}"
    "${VENV_PYTHON}" -m alembic upgrade head
  )
}

start_infra() {
  if (( SKIP_INFRA )); then
    echo "[infra] 跳过启动，仍执行环境 doctor"
    "${DEV_SERVICES_SCRIPT}" doctor
    return
  fi
  if [[ ! -x "${DEV_SERVICES_SCRIPT}" ]]; then
    echo "未找到可执行的 ${DEV_SERVICES_SCRIPT}" >&2
    return 1
  fi
  echo "[infra] ./scripts/dev-services.sh start"
  "${DEV_SERVICES_SCRIPT}" start
}

start_apps() {
  local api_health_url
  local frontend_url
  require_backend_env || return
  require_backend_venv || return
  validate_health_settings || return
  ensure_runtime_dirs || return
  prepend_node24_path
  validate_api_binding || return

  if (( ! SKIP_MIGRATE )); then
    run_migrate || return
  else
    echo "[migrate] 跳过（--skip-migrate）"
  fi

  api_health_url="$(http_url_for "${API_HOST}" "${API_PORT}" "/api/v1/health")"
  frontend_url="$(http_url_for "${FRONTEND_HOST}" "${FRONTEND_PORT}" "/imports")"

  if is_port_listening "${API_HOST}" "${API_PORT}" && ! service_is_managed_running api; then
    if curl --silent --fail --max-time 2 "${api_health_url}" >/dev/null 2>&1; then
      echo "[skip] api: 已复用健康的非托管服务 ${API_HOST}:${API_PORT}"
    else
      echo "端口 ${API_HOST}:${API_PORT} 已被其他进程占用，且 API 健康检查失败。" >&2
      return 1
    fi
  else
    start_managed_process api "${BACKEND_DIR}" "$(signature_for api)" \
      env OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES \
      "${VENV_PYTHON}" -m uvicorn app.main:app \
      --host "$(bind_host_for "${API_HOST}")" --port "${API_PORT}" || return
  fi

  claim_celery_lock || return
  if service_is_managed_running celery; then
    rm -f -- "${CELERY_LOCK}/starter"
    if [[ ! -f "${CELERY_LOCK}/owner" ]]; then
      publish_celery_lock || return
    fi
    echo "[skip] celery 已在运行 (pid ${MANAGED_PID})"
  else
    if ! start_managed_process celery "${BACKEND_DIR}" "$(signature_for celery)" \
      env OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES \
      "${VENV_CELERY}" -A app.tasks.celery_app worker \
      --beat --pool=solo --loglevel=info \
      --without-gossip --without-mingle --without-heartbeat; then
      safe_remove_lock_dir "${CELERY_LOCK}"
      return 1
    fi
    publish_celery_lock || return
  fi

  if (( ! SKIP_FRONTEND )); then
    if is_port_listening "${FRONTEND_HOST}" "${FRONTEND_PORT}" && ! service_is_managed_running frontend; then
      if curl --silent --fail --max-time 2 "${frontend_url}" >/dev/null 2>&1; then
        echo "[skip] frontend: 已复用可访问的非托管服务 ${FRONTEND_HOST}:${FRONTEND_PORT}"
      else
        echo "端口 ${FRONTEND_HOST}:${FRONTEND_PORT} 已被其他进程占用，且 /imports 不可访问。" >&2
        return 1
      fi
    else
      if [[ ! -d "${FRONTEND_DIR}/node_modules" ]]; then
        echo "未找到 frontend/node_modules；请先执行 ./scripts/dev-services.sh bootstrap。" >&2
        return 1
      fi
      start_managed_process frontend "${FRONTEND_DIR}" "$(signature_for frontend)" \
        env "PATH=${PATH}" "BACKEND_INTERNAL_URL=$(backend_internal_url)" \
        npm run dev -- --hostname "$(bind_host_for "${FRONTEND_HOST}")" --port "${FRONTEND_PORT}" || return
    fi
  else
    echo "[frontend] 跳过（--skip-frontend）"
  fi

  wait_for_port api "${API_HOST}" "${API_PORT}" || return
  wait_for_http api "${api_health_url}" || return
  wait_for_celery || return
  if (( ! SKIP_FRONTEND )); then
    wait_for_port frontend "${FRONTEND_HOST}" "${FRONTEND_PORT}" || return
    wait_for_http frontend "${frontend_url}" || return
  fi

  echo
  echo "全部服务已就绪："
  echo "  API      ${api_health_url}"
  if (( ! SKIP_FRONTEND )); then
    echo "  Frontend ${frontend_url}"
  fi
  echo "  日志目录 ${LOG_DIR}"
}

rollback_started_services() {
  local service_name
  if [[ -z "${STARTED_SERVICES}" ]]; then
    return 0
  fi
  echo "启动失败，回滚本次新启动的应用进程。" >&2
  for service_name in ${STARTED_SERVICES}; do
    stop_managed_process "${service_name}" || true
  done
  STARTED_SERVICES=""
}

print_service_status_line() {
  local service_name=$1
  local host=$2
  local port=$3
  local process_id="-"
  local managed="no"
  local alive="no"
  local listening="no"
  local probe_host
  if read_process_record "${service_name}"; then
    process_id=${MANAGED_PID}
    managed="yes"
    if record_matches_process "${MANAGED_PID}" "${MANAGED_PGID}" "${MANAGED_SIGNATURE}"; then
      alive="yes"
    else
      alive="stale"
    fi
  fi
  if [[ -n "${host}" && -n "${port}" ]]; then
    probe_host="$(probe_host_for "${host}")"
    if [[ -x "${VENV_PYTHON}" ]] && is_port_listening "${host}" "${port}"; then
      listening="yes"
    elif (echo >/dev/tcp/"${probe_host}"/"${port}") >/dev/null 2>&1; then
      listening="yes"
    fi
  fi
  printf '  %-9s managed=%-3s alive=%-5s pid=%-8s listen=%s\n' \
    "${service_name}" "${managed}" "${alive}" "${process_id}" "${listening}"
}

cmd_status() {
  local api_health_url
  api_health_url="$(http_url_for "${API_HOST}" "${API_PORT}" "/api/v1/health")"
  echo "基础设施（dev-services）:"
  if [[ -x "${DEV_SERVICES_SCRIPT}" ]]; then
    "${DEV_SERVICES_SCRIPT}" status || true
  else
    echo "  未找到 dev-services.sh"
  fi
  echo
  echo "应用进程:"
  print_service_status_line api "${API_HOST}" "${API_PORT}"
  print_service_status_line celery "" ""
  print_service_status_line frontend "${FRONTEND_HOST}" "${FRONTEND_PORT}"
  if curl --silent --fail --max-time 2 "${api_health_url}" >/dev/null 2>&1; then
    echo "  health    API ok"
  else
    echo "  health    API unreachable"
  fi
}

cmd_stop() {
  local stop_infra=0
  local status=0
  local arg
  for arg in "$@"; do
    case "${arg}" in
      --stop-infra) stop_infra=1 ;;
      *) echo "未知 stop 选项: ${arg}" >&2; usage; return 64 ;;
    esac
  done
  ensure_runtime_dirs
  stop_managed_process frontend || status=1
  stop_managed_process celery || status=1
  stop_managed_process api || status=1
  if (( stop_infra )); then
    "${DEV_SERVICES_SCRIPT}" stop || status=1
  fi
  return "${status}"
}

cmd_logs() {
  local target=${1:-all}
  ensure_runtime_dirs
  case "${target}" in
    api|celery|frontend)
      local log_file
      log_file="$(log_file_for "${target}")"
      [[ -f "${log_file}" ]] || { echo "尚无日志文件: ${log_file}" >&2; return 1; }
      tail -n 200 -f -- "${log_file}"
      ;;
    all)
      local files=()
      local service_name
      for service_name in api celery frontend; do
        if [[ -f "$(log_file_for "${service_name}")" ]]; then
          files+=("$(log_file_for "${service_name}")")
        fi
      done
      if (( ${#files[@]} == 0 )); then
        echo "尚无应用日志；请先 start。" >&2
        return 1
      fi
      tail -n 100 -f -- "${files[@]}"
      ;;
    *) echo "未知日志目标: ${target}（api|celery|frontend|all）" >&2; return 64 ;;
  esac
}

parse_start_options() {
  local arg
  for arg in "$@"; do
    case "${arg}" in
      --skip-infra) SKIP_INFRA=1 ;;
      --skip-migrate) SKIP_MIGRATE=1 ;;
      --skip-frontend) SKIP_FRONTEND=1 ;;
      -h|--help) usage; return 2 ;;
      *) echo "未知 start 选项: ${arg}" >&2; usage; return 64 ;;
    esac
  done
}

cmd_start() {
  STARTED_SERVICES=""
  start_infra || return
  if start_apps; then
    return 0
  else
    local status=$?
    rollback_started_services
    return "${status}"
  fi
}

main() {
  local command_name=${1-}
  [[ -n "${command_name}" ]] || { usage; return 64; }
  shift || true
  case "${command_name}" in
    start)
      if parse_start_options "$@"; then
        :
      else
        local option_status=$?
        [[ "${option_status}" == "2" ]] && return 0
        return "${option_status}"
      fi
      acquire_operation_lock
      trap release_operation_lock EXIT
      trap 'exit 130' INT TERM
      cmd_start
      ;;
    stop)
      acquire_operation_lock
      trap release_operation_lock EXIT
      trap 'exit 130' INT TERM
      cmd_stop "$@"
      ;;
    restart)
      if parse_start_options "$@"; then
        :
      else
        local option_status=$?
        [[ "${option_status}" == "2" ]] && return 0
        return "${option_status}"
      fi
      acquire_operation_lock
      trap release_operation_lock EXIT
      trap 'exit 130' INT TERM
      cmd_stop
      cmd_start
      ;;
    status) cmd_status ;;
    logs) cmd_logs "${1:-all}" ;;
    -h|--help|help) usage ;;
    *) echo "未知命令: ${command_name}" >&2; usage; return 64 ;;
  esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
