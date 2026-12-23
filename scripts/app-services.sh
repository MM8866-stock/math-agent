#!/usr/bin/env bash
# 后台启动本工作树的应用进程：后端 API、Celery worker、Celery beat、前端开发服务器、学生端。
# 学生端（portal）是唯一允许经隧道对公网暴露的进程，只含学生路由与静态页面。
# 代码位置由脚本自身所在目录推导，因此放在哪个工作树就启动哪个工作树的代码。
# PostgreSQL 与 Redis 由 scripts/dev-services.sh 管理，这里只做可达性检查。
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
# 本机启用远端托管代理（如已迁移至 meng-wsl）时，将启停、状态与交付重启委托给远端同步脚本，
# 避免误杀本机转发隧道或在本机重复拉起服务；确需本机执行可设置 MATH_AGENT_FORCE_LOCAL=1。
REMOTE_DELEGATE="${HOME}/.local/share/meng-wsl-autostart/sync-mathagent.sh"
if [[ -z "${MATH_AGENT_FORCE_LOCAL:-}" && -x "${REMOTE_DELEGATE}" ]] && "${REMOTE_DELEGATE}" --matches-repo "${ROOT_DIR}"; then
  exec "${REMOTE_DELEGATE}" --mode=app-services --repo="${ROOT_DIR}" "$@"
fi
BACKEND_DIR="${ROOT_DIR}/backend"
FRONTEND_DIR="${ROOT_DIR}/frontend"
RUNTIME_DIR="${ROOT_DIR}/.runtime"
PID_DIR="${RUNTIME_DIR}/pids"
LOG_DIR="${RUNTIME_DIR}/logs"
# 用 python -m 而非 .venv/bin/uvicorn 等包装脚本：包装脚本的 shebang 写死了创建虚拟
# 环境时的绝对路径，工作树改名或删除后就会失效，而 python 本身是符号链接，始终可用。
VENV_PYTHON="${BACKEND_DIR}/.venv/bin/python"

API_HOST="${MATH_AGENT_API_HOST-127.0.0.1}"
API_PORT="${MATH_AGENT_API_PORT:-8000}"
WEB_PORT="${MATH_AGENT_WEB_PORT:-3000}"
PORTAL_PORT="${MATH_AGENT_PORTAL_PORT:-8100}"
DB_PORT="${MATH_AGENT_DB_PORT:-5432}"
REDIS_PORT="${MATH_AGENT_REDIS_PORT:-6379}"

ALL_SERVICES="api worker english-worker beat web portal"
STOP_TIMEOUT_SECONDS="${MATH_AGENT_STOP_TIMEOUT_SECONDS:-15}"
READY_TIMEOUT_SECONDS="${MATH_AGENT_READY_TIMEOUT_SECONDS:-60}"
LOG_MAX_BYTES="${MATH_AGENT_LOG_MAX_BYTES:-52428800}"
LOG_BACKUPS="${MATH_AGENT_LOG_BACKUPS:-3}"

usage() {
  cat >&2 <<'EOF'
用法: scripts/app-services.sh <命令> [服务...]

命令:
  start     后台启动服务（默认全部）
  stop      停止服务（默认全部）
  restart   重启服务（默认全部）
  status    显示进程、端口与当前代码版本
  logs      跟踪日志（默认全部）

服务: api worker english-worker beat web portal

环境变量: MATH_AGENT_API_PORT(8000) MATH_AGENT_WEB_PORT(3000) MATH_AGENT_PORTAL_PORT(8100)
EOF
}

port_listener() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -n 1
}

service_pattern() {
  case "$1" in
    api) printf 'uvicorn' ;;
    worker|english-worker) printf 'celery' ;;
    beat) printf 'celery' ;;
    web) printf 'next\|npm' ;;
    portal) printf 'uvicorn' ;;
  esac
}

service_port() {
  case "$1" in
    api) printf '%s' "${API_PORT}" ;;
    web) printf '%s' "${WEB_PORT}" ;;
    portal) printf '%s' "${PORTAL_PORT}" ;;
    *) printf '' ;;
  esac
}

# pid 可能在进程退出后被系统复用，因此存活判断同时校验命令行特征。
service_pid() {
  local name="$1" pid_file="${PID_DIR}/$1.pid" pid
  [[ -f "${pid_file}" ]] || return 1
  pid="$(cat "${pid_file}" 2>/dev/null || true)"
  [[ "${pid}" =~ ^[0-9]+$ ]] || return 1
  kill -0 "${pid}" 2>/dev/null || return 1
  ps -o command= -p "${pid}" 2>/dev/null | grep -q -- "$(service_pattern "${name}")" || return 1
  printf '%s' "${pid}"
}

# 启动前按大小轮转单服务日志（默认上限 50 MiB，保留 3 份），避免长期运行撑爆磁盘。
rotate_log_if_needed() {
  local log_file="$1" size idx next_idx
  [[ -f "${log_file}" ]] || return 0
  [[ "${LOG_MAX_BYTES}" =~ ^[0-9]+$ ]] && (( LOG_MAX_BYTES > 0 )) || return 0
  size="$(wc -c < "${log_file}" | tr -d ' ')"
  (( size >= LOG_MAX_BYTES )) || return 0
  if [[ "${LOG_BACKUPS}" =~ ^[0-9]+$ ]] && (( LOG_BACKUPS > 0 )); then
    rm -f "${log_file}.${LOG_BACKUPS}"
    for (( idx = LOG_BACKUPS - 1; idx >= 1; idx-- )); do
      next_idx=$(( idx + 1 ))
      [[ -f "${log_file}.${idx}" ]] && mv -f "${log_file}.${idx}" "${log_file}.${next_idx}"
    done
    mv -f "${log_file}" "${log_file}.1"
  else
    : > "${log_file}"
  fi
}

# 三个标准流都要接到日志或 /dev/null：只要后台进程还持有调用方的管道写端，
# 管道另一头就读不到 EOF，脚本经 `| tail` 调用时会一直挂住。
# 用独立会话（os.setsid）+ 忽略 SIGHUP 再 execvp 启动，避免调用终端退出时向
# Celery 等覆写 SIGHUP 处理器的后台服务发送挂断信号，导致 worker 池异常重启。
spawn_service() {
  local name="$1" cwd="$2"
  shift 2
  rotate_log_if_needed "${LOG_DIR}/${name}.log"
  (
    cd "${cwd}" || exit 1
    exec </dev/null >>"${LOG_DIR}/${name}.log" 2>&1
    "${VENV_PYTHON}" -S -c 'import os, signal, sys
signal.signal(signal.SIGHUP, signal.SIG_IGN)
try:
    os.setsid()
except PermissionError:
    pass
os.execvp(sys.argv[1], sys.argv[1:])' "$@" &
    printf '%s' "$!" >"${PID_DIR}/${name}.pid"
  )
}

# api/web 以端口进入监听为就绪信号；worker/beat 没有端口，只要求进程活过启动期。
wait_ready() {
  local name="$1" port="$2" waited=0 limit=$(( READY_TIMEOUT_SECONDS * 5 ))
  if [[ -z "${port}" ]]; then
    sleep 2
    service_pid "${name}" >/dev/null
    return
  fi
  while (( waited < limit )); do
    service_pid "${name}" >/dev/null || return 1
    [[ -z "$(port_listener "${port}")" ]] || return 0
    sleep 0.2
    waited=$((waited + 1))
  done
  return 1
}

validate_services() {
  local name
  for name in "$@"; do
    case " ${ALL_SERVICES} " in
      *" ${name} "*) ;;
      *) echo "未知服务：${name}" >&2; return 64 ;;
    esac
  done
}

require_prerequisites() {
  local missing=""
  [[ -f "${BACKEND_DIR}/.env" ]] || missing="${missing}\n  backend/.env 缺失：先执行 scripts/native-env.sh init-env"
  [[ -x "${VENV_PYTHON}" ]] || missing="${missing}\n  后端虚拟环境缺失：先执行 scripts/native-env.sh bootstrap"
  [[ -d "${FRONTEND_DIR}/node_modules" ]] || missing="${missing}\n  前端依赖缺失：在 frontend 下执行 npm install"
  if [[ -n "${missing}" ]]; then
    printf '环境未就绪：%b\n' "${missing}" >&2
    return 1
  fi
}

require_dependency_services() {
  local missing=""
  [[ -n "$(port_listener "${DB_PORT}")" ]] || missing="${missing} PostgreSQL(${DB_PORT})"
  [[ -n "$(port_listener "${REDIS_PORT}")" ]] || missing="${missing} Redis(${REDIS_PORT})"
  if [[ -n "${missing}" ]]; then
    echo "依赖服务未就绪：${missing# }" >&2
    echo "请先执行：${ROOT_DIR}/scripts/dev-services.sh start" >&2
    return 1
  fi
}

start_service() {
  local name="$1" pid port occupant log
  if pid="$(service_pid "${name}")"; then
    echo "${name}: 已在运行 (pid ${pid})"
    return 0
  fi
  port="$(service_port "${name}")"
  if [[ -n "${port}" ]]; then
    occupant="$(port_listener "${port}")"
    if [[ -n "${occupant}" ]]; then
      echo "${name}: 端口 ${port} 被 pid ${occupant} 占用，未启动" >&2
      return 1
    fi
  fi

  log="${LOG_DIR}/${name}.log"
  case "${name}" in
    api)
      spawn_service api "${BACKEND_DIR}" \
        "${VENV_PYTHON}" -m uvicorn app.main:app \
        --host "${API_HOST}" --port "${API_PORT}" --no-proxy-headers --reload --reload-dir app
      ;;
    worker)
      spawn_service worker "${BACKEND_DIR}" \
        "${VENV_PYTHON}" -m celery -A app.tasks.celery_app worker -Q celery --loglevel=info
      ;;
    english-worker)
      spawn_service english-worker "${BACKEND_DIR}" \
        "${VENV_PYTHON}" -m celery -A app.tasks.celery_app worker -Q english_nlp \
        --concurrency=1 --hostname=english@%h --loglevel=info
      ;;
    beat)
      spawn_service beat "${BACKEND_DIR}" \
        "${VENV_PYTHON}" -m celery -A app.tasks.celery_app beat \
        --loglevel=info --schedule "${RUNTIME_DIR}/celerybeat-schedule"
      ;;
    web)
      # Next.js 16 Turbopack 的 .next/dev 持久缓存在终止重启后可能损坏路由映射导致 404，
      # 确认无前端进程运行后清理 dev 缓存再启动，不影响 .next 生产构建产物。
      rm -rf "${FRONTEND_DIR}/.next/dev"
      spawn_service web "${FRONTEND_DIR}" env PORT="${WEB_PORT}" npm run dev -- --hostname 127.0.0.1
      ;;
    portal)
      spawn_service portal "${BACKEND_DIR}" \
        "${VENV_PYTHON}" -m uvicorn app.student_portal.main:app \
        --host 127.0.0.1 --port "${PORTAL_PORT}" --no-proxy-headers --reload --reload-dir app
      ;;
  esac

  if wait_ready "${name}" "${port}" && pid="$(service_pid "${name}")"; then
    echo "${name}: 已启动 (pid ${pid})  日志 ${log}"
  else
    echo "${name}: 启动失败，请查看 ${log}" >&2
    return 1
  fi
}

# 递归收集后代 pid。npm run dev 会派生 node，再派生 next-server；只终止直接子进程
# 会让更深的子进程变成孤儿继续占用端口。
descendants() {
  local parent="$1" child
  for child in $(ps -eo pid=,ppid= | awk -v parent="${parent}" '$2 == parent {print $1}'); do
    descendants "${child}"
    printf '%s\n' "${child}"
  done
}

# 先终止后代再终止根进程，避免父进程在被终止前重新拉起子进程。
terminate_tree() {
  local root="$1" signal="${2:-TERM}" target
  local -a targets=()
  while IFS= read -r target; do
    [[ -n "${target}" ]] && targets+=("${target}")
  done < <(descendants "${root}")
  # macOS 自带 bash 3.2 在 `set -u` 下展开空数组会报 unbound variable，
  # 因此这里用带默认值的展开，而不是直接写 "${targets[@]}"。
  for target in ${targets[@]+"${targets[@]}"}; do
    kill "-${signal}" "${target}" 2>/dev/null || true
  done
  kill "-${signal}" "${root}" 2>/dev/null || true
}

stop_service() {
  local name="$1" pid_file="${PID_DIR}/$1.pid" pid port waited worker_owner=""
  port="$(service_port "${name}")"
  if ! pid="$(service_pid "${name}")"; then
    rm -f "${pid_file}"
    # pid 文件可能已丢失而进程仍在：按端口兜底回收，否则下次 start 会被占用拦下。
    if [[ -n "${port}" && -n "$(port_listener "${port}")" ]]; then
      terminate_tree "$(port_listener "${port}")"
      sleep 1
    fi
    if [[ -n "${port}" && -n "$(port_listener "${port}")" ]]; then
      echo "${name}: 未记录 pid，但端口 ${port} 仍被 pid $(port_listener "${port}") 占用" >&2
      return 1
    fi
    echo "${name}: 未运行"
    return 0
  fi
  if [[ "${name}" == *worker ]]; then
    worker_owner="$(cd "${BACKEND_DIR}" && "${VENV_PYTHON}" -m app.services.imports.worker_leases --identify-pid "${pid}")" || return 1
  fi
  terminate_tree "${pid}" TERM
  waited=0
  while kill -0 "${pid}" 2>/dev/null; do
    if (( waited >= STOP_TIMEOUT_SECONDS * 5 )); then
      echo "${name}: ${STOP_TIMEOUT_SECONDS} 秒内未优雅退出 (pid ${pid})，升级发送 SIGKILL" >&2
      terminate_tree "${pid}" KILL
      local kill_waited=0
      while kill -0 "${pid}" 2>/dev/null; do
        if (( kill_waited >= 25 )); then
          echo "${name}: SIGKILL 后仍未退出 (pid ${pid})" >&2
          return 1
        fi
        sleep 0.2
        kill_waited=$((kill_waited + 1))
      done
      break
    fi
    sleep 0.2
    waited=$((waited + 1))
  done
  # Worker lifetime flock is inherited by its execution children. The helper only
  # releases leases after every holder has exited; a surviving child stays fenced.
  if [[ "${name}" == *worker && -n "${worker_owner}" ]]; then
    (cd "${BACKEND_DIR}" && "${VENV_PYTHON}" -m app.services.imports.worker_leases --owner "${worker_owner}" --wait "${STOP_TIMEOUT_SECONDS}") || return 1
  fi
  # 端口仍被占用说明还有没被进程树覆盖的残留，直接回收，避免下次启动被拦下。
  if [[ -n "${port}" ]]; then
    waited=0
    while [[ -n "$(port_listener "${port}")" ]]; do
      if (( waited >= STOP_TIMEOUT_SECONDS * 5 )); then
        echo "${name}: 端口 ${port} 仍被 pid $(port_listener "${port}") 占用" >&2
        return 1
      fi
      terminate_tree "$(port_listener "${port}")"
      sleep 0.2
      waited=$((waited + 1))
    done
  fi
  rm -f "${pid_file}"
  echo "${name}: 已停止"
}

show_status() {
  local name pid port occupant
  printf '代码位置 %s\n' "${ROOT_DIR}"
  if git -C "${ROOT_DIR}" rev-parse --git-dir >/dev/null 2>&1; then
    printf '当前分支 %s @ %s\n' \
      "$(git -C "${ROOT_DIR}" rev-parse --abbrev-ref HEAD)" \
      "$(git -C "${ROOT_DIR}" log -1 --format='%h %s')"
    if [[ -n "$(git -C "${ROOT_DIR}" status --porcelain 2>/dev/null)" ]]; then
      printf '工作区有未提交改动\n'
    fi
  fi
  printf '\n'
  for name in "$@"; do
    port="$(service_port "${name}")"
    if pid="$(service_pid "${name}")"; then
      printf '%-7s 运行中 pid %-7s' "${name}" "${pid}"
    else
      printf '%-7s 未运行%14s' "${name}" ''
    fi
    if [[ -n "${port}" ]]; then
      # lsof exits nonzero when no listener matches; keep reporting the other services.
      if occupant="$(port_listener "${port}")" && [[ -n "${occupant}" ]]; then
        printf ' 端口 %s (pid %s)' "${port}" "${occupant}"
      else
        printf ' 端口 %s (未查到监听)' "${port}"
      fi
    fi
    printf '\n'
  done
}

follow_logs() {
  local name files=()
  for name in "$@"; do
    files+=("${LOG_DIR}/${name}.log")
    [[ -f "${LOG_DIR}/${name}.log" ]] || : >"${LOG_DIR}/${name}.log"
  done
  tail -n 40 -F "${files[@]}"
}

command_name="${1-}"
case "${command_name}" in
  start|stop|restart|status|logs) shift ;;
  *) usage; exit 64 ;;
esac

if (( $# )); then
  validate_services "$@"
  services=("$@")
else
  # shellcheck disable=SC2206
  services=(${ALL_SERVICES})
fi

# Validate before stopping services on restart; stop/status remain usable even
# if an unrelated inherited API_HOST is unsafe or empty.
if [[ "${command_name}" == "start" || "${command_name}" == "restart" ]]; then
  if [[ "${API_HOST}" != "127.0.0.1" ]]; then
    echo "MATH_AGENT_API_HOST 必须为 127.0.0.1（仅本机访问）" >&2
    exit 64
  fi
fi

mkdir -p -- "${PID_DIR}" "${LOG_DIR}"

case "${command_name}" in
  start)
    require_prerequisites
    require_dependency_services
    failed=0
    for service in "${services[@]}"; do
      start_service "${service}" || failed=1
    done
    printf '\n后端 http://%s:%s   前端 http://127.0.0.1:%s   学生端 http://127.0.0.1:%s\n' \
      "${API_HOST}" "${API_PORT}" "${WEB_PORT}" "${PORTAL_PORT}"
    exit "${failed}"
    ;;
  stop)
    failed=0
    for service in "${services[@]}"; do
      stop_service "${service}" || failed=1
    done
    exit "${failed}"
    ;;
  restart)
    failed=0
    for service in "${services[@]}"; do
      stop_service "${service}" || failed=1
    done
    require_prerequisites
    require_dependency_services
    for service in "${services[@]}"; do
      start_service "${service}" || failed=1
    done
    printf '\n后端 http://%s:%s   前端 http://127.0.0.1:%s   学生端 http://127.0.0.1:%s\n' \
      "${API_HOST}" "${API_PORT}" "${WEB_PORT}" "${PORTAL_PORT}"
    exit "${failed}"
    ;;
  status)
    show_status "${services[@]}"
    ;;
  logs)
    follow_logs "${services[@]}"
    ;;
esac
