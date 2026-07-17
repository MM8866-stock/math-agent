#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
RUNTIME_ENV_FILE="${MATH_AGENT_RUNTIME_ENV_FILE:-${ROOT_DIR}/.env.runtime}"
SOURCE_ENV_FILE="${MATH_AGENT_SOURCE_ENV_FILE-${ROOT_DIR}/backend/.env}"
RUNTIME_TOOLS_IMAGE="${MATH_AGENT_RUNTIME_TOOLS_IMAGE:-math-agent-runtime-tools:local}"
RUNTIME_TOOLS_DOCKERFILE="${ROOT_DIR}/scripts/runtime-tools.Dockerfile"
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

build_runtime_tools() {
  docker build \
    --file "${RUNTIME_TOOLS_DOCKERFILE}" \
    --tag "${RUNTIME_TOOLS_IMAGE}" \
    "${ROOT_DIR}"
}

initialize_runtime() {
  local runtime_dir runtime_name
  runtime_dir="$(cd -- "$(dirname -- "${RUNTIME_ENV_FILE}")" && pwd -P)"
  runtime_name="$(basename -- "${RUNTIME_ENV_FILE}")"

  local docker_args=(docker run --rm)
  local uid gid
  uid="$(id -u)"
  gid="$(id -g)"
  if [[ "${uid}" =~ ^[0-9]+$ && "${gid}" =~ ^[0-9]+$ ]]; then
    docker_args+=(--user "${uid}:${gid}")
  fi
  docker_args+=(
    --mount "type=bind,source=${runtime_dir},target=/runtime"
  )

  local runtime_args=(init --runtime "/runtime/${runtime_name}")
  if [[ -n "${SOURCE_ENV_FILE}" ]]; then
    if [[ ! -f "${SOURCE_ENV_FILE}" ]]; then
      if [[ -n "${MATH_AGENT_SOURCE_ENV_FILE+x}" ]]; then
        echo "显式指定的运行配置迁移源不存在。" >&2
        return 1
      fi
    else
      local source_dir source_name
      source_dir="$(cd -- "$(dirname -- "${SOURCE_ENV_FILE}")" && pwd -P)"
      source_name="$(basename -- "${SOURCE_ENV_FILE}")"
      docker_args+=(
        --mount "type=bind,source=${source_dir},target=/source,readonly"
      )
      runtime_args+=(--source "/source/${source_name}")
    fi
  fi

  "${docker_args[@]}" "${RUNTIME_TOOLS_IMAGE}" "${runtime_args[@]}"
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

run_doctor() {
  doctor_failures=0
  doctor_check "Docker CLI" docker version
  doctor_check "Docker Compose" docker compose version
  doctor_check "Docker Engine" docker info
  doctor_check "runtime-tools image" docker image inspect "${RUNTIME_TOOLS_IMAGE}"
  doctor_check "runtime configuration" runtime_file_is_valid
  doctor_check "stable Compose contract" "${compose_base[@]}" config --quiet
  doctor_check \
    "development Compose contract" \
    "${compose_base[@]}" -f "${ROOT_DIR}/compose.dev.yml" config --quiet

  if (( doctor_failures > 0 )); then
    echo "Environment doctor found ${doctor_failures} failing checks."
    return 1
  fi
  echo "Environment doctor passed all checks."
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
    build_runtime_tools
    initialize_runtime
    run_doctor
    warn_for_lan_binding
    "${compose_base[@]}" up -d --build --pull missing --remove-orphans
    ;;
  dev)
    validate_wait_settings
    wait_for_docker
    build_runtime_tools
    initialize_runtime
    run_doctor
    warn_for_lan_binding
    "${compose_base[@]}" \
      -f "${ROOT_DIR}/compose.dev.yml" \
      up -d --build --pull missing --remove-orphans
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
