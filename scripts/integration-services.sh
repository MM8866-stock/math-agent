#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
RUNTIME_ENV_FILE="${MATH_AGENT_RUNTIME_ENV_FILE:-${ROOT_DIR}/.env.runtime}"
STORAGE_VOLUME="${MATH_AGENT_STORAGE_VOLUME:-math-agent-storage-data}"
DOCKER_READY_TIMEOUT_SECONDS="${MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS:-180}"
DOCKER_READY_POLL_SECONDS="${MATH_AGENT_DOCKER_READY_POLL_SECONDS:-2}"

usage() {
  echo "用法: $0 {doctor|start|dev|stop|status|logs}" >&2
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

runtime_file_is_valid() {
  [[ -f "${RUNTIME_ENV_FILE}" ]] || return 1

  local mode
  if [[ "$(uname -s)" == "Darwin" ]]; then
    mode="$(stat -f '%Lp' "${RUNTIME_ENV_FILE}" 2>/dev/null)" || return 1
  else
    mode="$(stat -c '%a' "${RUNTIME_ENV_FILE}" 2>/dev/null)" || return 1
  fi
  [[ "${mode}" == "600" ]] || return 1

  local key
  for key in \
    POSTGRES_USER \
    POSTGRES_PASSWORD \
    POSTGRES_DB \
    DATABASE_URL_ASYNC \
    DATABASE_URL_SYNC \
    REDIS_URL \
    MINERU_TOKEN \
    SILICONFLOW_API_KEY \
    MODEL_SECRET_ENCRYPTION_KEY; do
    grep -Eq "^${key}=" "${RUNTIME_ENV_FILE}" || return 1
  done
}

doctor_failures=0

doctor_check() {
  local label=${1}
  shift
  if "$@" >/dev/null 2>&1; then
    echo "[PASS] ${label}"
  else
    echo "[FAIL] ${label}"
    doctor_failures=$((doctor_failures + 1))
  fi
}

compose_base=(
  docker compose
  --env-file "${RUNTIME_ENV_FILE}"
  -f "${ROOT_DIR}/compose.integration.yml"
)

run_doctor() {
  doctor_failures=0
  doctor_check "Docker CLI" docker version
  doctor_check "Docker Compose" docker compose version
  doctor_check "Docker Engine" docker info
  doctor_check "runtime configuration" runtime_file_is_valid
  doctor_check "storage volume" docker volume inspect "${STORAGE_VOLUME}"
  doctor_check "stable integration Compose" "${compose_base[@]}" config --quiet
  doctor_check \
    "integration development Compose" \
    "${compose_base[@]}" -f "${ROOT_DIR}/compose.integration.dev.yml" config --quiet

  if (( doctor_failures > 0 )); then
    echo "Environment doctor found ${doctor_failures} failing checks."
    return 1
  fi
  echo "Environment doctor passed all checks."
}

command_name="${1-}"
case "${command_name}" in
  doctor|start|dev|stop|status|logs)
    ;;
  *)
    usage
    exit 64
    ;;
esac

case "${command_name}" in
  doctor)
    run_doctor
    ;;
  start)
    validate_wait_settings
    wait_for_docker
    run_doctor
    "${compose_base[@]}" up -d --build --pull missing --wait
    ;;
  dev)
    validate_wait_settings
    wait_for_docker
    run_doctor
    dev_compose=(
      "${compose_base[@]}"
      -f "${ROOT_DIR}/compose.integration.dev.yml"
    )
    "${dev_compose[@]}" up -d --build --pull missing --wait
    exec "${dev_compose[@]}" watch --no-up
    ;;
  stop)
    "${compose_base[@]}" down
    ;;
  status)
    "${compose_base[@]}" ps
    ;;
  logs)
    "${compose_base[@]}" logs --follow --tail=200
    ;;
esac
