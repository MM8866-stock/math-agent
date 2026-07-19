#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
BACKEND_ENV_FILE="${MATH_AGENT_BACKEND_ENV_FILE:-${ROOT_DIR}/backend/.env}"
NATIVE_ENV_SCRIPT="${MATH_AGENT_NATIVE_ENV_SCRIPT:-${ROOT_DIR}/scripts/native-env.sh}"
DOCKER_READY_TIMEOUT_SECONDS="${MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS:-180}"
DOCKER_READY_POLL_SECONDS="${MATH_AGENT_DOCKER_READY_POLL_SECONDS:-2}"

usage() {
  echo "用法: $0 {doctor|init-env|bootstrap|start|stop|status|logs}" >&2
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

ensure_backend_env() {
  if [[ ! -f "${BACKEND_ENV_FILE}" ]]; then
    echo "未找到 backend/.env；请先执行 ./scripts/native-env.sh init-env。" >&2
    return 1
  fi
}

compose_base=(
  docker compose
  --env-file "${BACKEND_ENV_FILE}"
  -f "${ROOT_DIR}/compose.yml"
)

command_name="${1-}"
case "${command_name}" in
  doctor|init-env|bootstrap|start|stop|status|logs)
    ;;
  *)
    usage
    exit 64
    ;;
esac

case "${command_name}" in
  doctor|init-env|bootstrap)
    exec "${NATIVE_ENV_SCRIPT}" "${command_name}"
    ;;
  start)
    validate_wait_settings
    wait_for_docker
    ensure_backend_env
    "${compose_base[@]}" config --quiet
    "${compose_base[@]}" up -d --wait db redis
    ;;
  stop)
    "${compose_base[@]}" stop db redis
    ;;
  status)
    "${compose_base[@]}" ps db redis
    ;;
  logs)
    "${compose_base[@]}" logs --follow --tail=200 db redis
    ;;
esac
