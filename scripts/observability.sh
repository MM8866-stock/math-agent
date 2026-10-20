#!/usr/bin/env bash
# Independent, opt-in local logging stack. Never sources the application .env.
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
COMPOSE_FILE="${ROOT_DIR}/compose.observability.yml"
PROJECT="math-agent-observability"
PRIVATE_DIR="${ROOT_DIR}/.runtime/observability"
PASSWORD_FILE="${PRIVATE_DIR}/grafana-admin-password"
GRAFANA_URL="http://127.0.0.1:3001"

usage() {
  printf '%s\n' \
    '用法: scripts/observability.sh <命令> [参数]' \
    '  init          生成本机管理员密码（幂等，不覆盖已有密码）' \
    '  start         仅启动独立日志栈；固定 127.0.0.1:3001' \
    '  status        检查三个容器与就绪端点；未就绪返回非零' \
    '  stop          仅停止日志栈，保留容器、数据和采集位置' \
    '  logs [服务]   跟踪日志栈自身日志（loki|alloy|grafana）' \
    '  config        显示独立 Compose 配置（不含密码内容）' \
    '  credentials   显式显示本机 Grafana 管理员凭据' >&2
}

fail() { printf '%s\n' "$*" >&2; return 1; }

require_docker() {
  command -v docker >/dev/null 2>&1 || { fail '缺少 Docker CLI。'; return 1; }
  docker compose version >/dev/null
}

compose() {
  # Explicit flags and an empty env file isolate this stack from application
  # Compose/.env and callers' COMPOSE_* project/file/profile overrides.
  env -u COMPOSE_FILE -u COMPOSE_PROJECT_NAME -u COMPOSE_PROFILES \
    -u COMPOSE_ENV_FILES -u COMPOSE_PATH_SEPARATOR \
    COMPOSE_DISABLE_ENV_FILE=1 \
    docker compose --env-file /dev/null --project-directory "${ROOT_DIR}" \
    --project-name "${PROJECT}" --file "${COMPOSE_FILE}" "$@"
}

file_mode() {
  if [[ "$(uname -s)" == Darwin ]]; then
    stat -f '%Lp' "$1"
  else
    stat -c '%a' "$1"
  fi
}

require_private_paths() {
  [[ ! -L "${ROOT_DIR}/.runtime" && ! -L "${PRIVATE_DIR}" && ! -L "${PASSWORD_FILE}" ]] || {
    fail '拒绝符号链接形式的日志栈私有路径。'; return 1;
  }
  [[ ! -e "${ROOT_DIR}/.runtime" || -d "${ROOT_DIR}/.runtime" ]] || {
    fail '.runtime 不是目录。'; return 1;
  }
  [[ ! -e "${PRIVATE_DIR}" || ( -d "${PRIVATE_DIR}" && -O "${PRIVATE_DIR}" ) ]] || {
    fail '日志栈私有目录类型或所有者不正确。'; return 1;
  }
  if [[ -d "${PRIVATE_DIR}" && "$(file_mode "${PRIVATE_DIR}")" != 700 ]]; then
    fail '已有日志栈私有目录权限必须为 0700；未自动修改。'; return 1;
  fi
}

require_password() {
  local password
  require_private_paths
  [[ -f "${PASSWORD_FILE}" && -O "${PASSWORD_FILE}" && -s "${PASSWORD_FILE}" ]] || {
    fail '管理员密码文件缺失、为空或所有者不正确；请先运行 init。'; return 1;
  }
  [[ "$(file_mode "${PASSWORD_FILE}")" == 600 ]] || {
    fail '已有管理员密码文件权限必须为 0600；未自动修改。'; return 1;
  }
  password="$(<"${PASSWORD_FILE}")"
  [[ "${password}" =~ ^[0-9a-f]{64}$ ]] || {
    fail '已有管理员密码必须为初始化生成的 64 位小写十六进制；未覆盖。'; return 1;
  }
  unset password
}

init_stack() {
  local password
  require_private_paths
  if [[ -e "${PASSWORD_FILE}" ]]; then
    require_password
    printf '%s\n' '保留已有 Grafana 管理员密码（未显示）。'
    return
  fi
  command -v openssl >/dev/null 2>&1 || { fail '缺少 openssl，无法生成随机密码。'; return 1; }
  (umask 077; mkdir -p "${PRIVATE_DIR}")
  password="$(openssl rand -hex 32)"
  [[ "${password}" =~ ^[0-9a-f]{64}$ ]] || { fail '随机密码生成失败。'; return 1; }
  # noclobber protects an existing secret even if another init races us.
  if ! (umask 077; set -o noclobber; printf '%s\n' "${password}" > "${PASSWORD_FILE}") 2>/dev/null; then
    require_password
    printf '%s\n' '保留并发生成的 Grafana 管理员密码（未显示）。'
    return
  fi
  require_password
  unset password
  printf '%s\n' '已初始化日志栈凭据；需要查看时显式运行 credentials。'
}

status_stack() {
  local service id state health failed=0
  compose ps --all
  for service in loki alloy grafana; do
    id="$(compose ps --all --quiet "${service}")" || return
    if [[ -z "${id}" || "${id}" == *$'\n'* ]]; then
      printf '%s: 缺失或容器数量异常\n' "${service}" >&2
      failed=1
      continue
    fi
    state="$(docker inspect --format '{{.State.Status}}' "${id}")" || return
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "${id}")" || return
    printf '%s: %s (health=%s)\n' "${service}" "${state}" "${health}"
    if [[ "${state}" != running || ( "${health}" != none && "${health}" != healthy ) ]]; then
      failed=1
    fi
  done
  [[ "${failed}" -eq 0 ]] || return 1
  # Grafana's stock image has curl; Loki/Alloy images do not. Use only the
  # internal network: there are deliberately no host-published Loki/Alloy ports.
  compose exec -T grafana curl --fail --silent --show-error --max-time 5 \
    http://127.0.0.1:3000/api/health >/dev/null || { fail 'Grafana 未就绪。'; return 1; }
  compose exec -T grafana curl --fail --silent --show-error --max-time 5 \
    http://loki:3100/ready >/dev/null || { fail 'Loki 未就绪。'; return 1; }
  compose exec -T grafana curl --fail --silent --show-error --max-time 5 \
    http://alloy:12345/-/ready >/dev/null || { fail 'Alloy 未就绪。'; return 1; }
  printf '%s\n' '日志栈三个就绪端点均可达。'
}

start_stack() {
  local attempt
  [[ -d "${ROOT_DIR}/.runtime/logs" && ! -L "${ROOT_DIR}/.runtime/logs" ]] || {
    fail '缺少常规 .runtime/logs 目录；请由业务服务管理器准备日志，不自动启动业务服务。'; return 1;
  }
  init_stack
  compose up --detach
  for ((attempt = 0; attempt < 60; attempt++)); do
    if status_stack >/dev/null 2>&1; then
      printf '日志栈已就绪：%s/d/math-agent-local-logs\n' "${GRAFANA_URL}"
      printf '%s\n' '密码未显示；显式运行 scripts/observability.sh credentials 查看。'
      return
    fi
    sleep 2
  done
  printf '%s\n' '日志栈未在等待期内就绪；保留容器供排查，不切换端口、不影响业务服务。' >&2
  status_stack
  return 1
}

command_name="${1:-}"
if [[ "$#" -gt 0 ]]; then shift; fi
case "${command_name}" in
  init|start|status|stop|config|credentials)
    [[ "$#" -eq 0 ]] || { usage; exit 64; }
    ;;
  logs)
    [[ "$#" -le 1 ]] || { usage; exit 64; }
    case "${1:-}" in ''|loki|alloy|grafana) ;; *) usage; exit 64 ;; esac
    ;;
  -h|--help|help) usage; exit 0 ;;
  *) usage; exit 64 ;;
esac

case "${command_name}" in
  init) init_stack ;;
  credentials)
    require_password
    printf 'URL: %s\nUsername: admin\nPassword: %s\n' "${GRAFANA_URL}" "$(<"${PASSWORD_FILE}")"
    ;;
  *)
    require_docker
    case "${command_name}" in
      start) start_stack ;;
      status) status_stack ;;
      stop) compose stop --timeout 30 ;;
      config) compose config ;;
      logs) compose logs --follow --tail 100 "$@" ;;
    esac
    ;;
esac
