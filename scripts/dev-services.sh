#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
RUNTIME_ENV_FILE="${MATH_AGENT_RUNTIME_ENV_FILE:-${ROOT_DIR}/.env.runtime}"
SOURCE_ENV_FILE="${MATH_AGENT_SOURCE_ENV_FILE:-${ROOT_DIR}/backend/.env}"
DOCKER_READY_TIMEOUT_SECONDS="${MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS:-180}"
DOCKER_READY_POLL_SECONDS="${MATH_AGENT_DOCKER_READY_POLL_SECONDS:-2}"

usage() {
  echo "用法: $0 {start|dev|stop|status|logs}" >&2
}

validate_wait_settings() {
  if [[ ! "${DOCKER_READY_TIMEOUT_SECONDS}" =~ ^[0-9]+$ ]]; then
    echo "MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS 必须是非负整数。" >&2
    exit 64
  fi
  if [[ ! "${DOCKER_READY_POLL_SECONDS}" =~ ^[0-9]+$ ]]; then
    echo "MATH_AGENT_DOCKER_READY_POLL_SECONDS 必须是非负整数。" >&2
    exit 64
  fi
}

request_docker_desktop() {
  if [[ "$(uname -s)" == "Darwin" ]] && command -v open >/dev/null 2>&1; then
    open -gja Docker >/dev/null 2>&1 || true
  fi
}

wait_for_docker() {
  if docker info >/dev/null 2>&1; then
    return
  fi

  request_docker_desktop
  local started_at=${SECONDS}
  while ! docker info >/dev/null 2>&1; do
    if (( SECONDS - started_at >= DOCKER_READY_TIMEOUT_SECONDS )); then
      echo "Docker Desktop 未在 ${DOCKER_READY_TIMEOUT_SECONDS} 秒内就绪。" >&2
      return 1
    fi
    sleep "${DOCKER_READY_POLL_SECONDS}"
  done
}

initialize_runtime() {
  python3 "${ROOT_DIR}/scripts/runtime_env.py" init \
    --runtime "${RUNTIME_ENV_FILE}" \
    --source "${SOURCE_ENV_FILE}"
}

warn_for_lan_binding() {
  if [[ "${MATH_AGENT_FRONTEND_BIND_ADDRESS:-127.0.0.1}" == "0.0.0.0" ]]; then
    echo "警告：前端已向局域网开放；访问者将拥有当前开发环境的管理员权限。" >&2
  fi
}

compose_base=(
  docker compose
  --env-file "${RUNTIME_ENV_FILE}"
  -f "${ROOT_DIR}/compose.yml"
)

command_name="${1-}"
case "${command_name}" in
  start|dev|stop|status|logs)
    ;;
  *)
    usage
    exit 64
    ;;
esac

case "${command_name}" in
  start)
    validate_wait_settings
    initialize_runtime
    wait_for_docker
    warn_for_lan_binding
    "${compose_base[@]}" up -d --build --remove-orphans
    ;;
  dev)
    validate_wait_settings
    initialize_runtime
    wait_for_docker
    warn_for_lan_binding
    "${compose_base[@]}" \
      -f "${ROOT_DIR}/compose.dev.yml" \
      up -d --build --remove-orphans
    ;;
  stop)
    "${compose_base[@]}" down --remove-orphans
    ;;
  status)
    "${compose_base[@]}" ps
    ;;
  logs)
    "${compose_base[@]}" logs --follow --tail=200
    ;;
esac
