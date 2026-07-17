#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
RUNTIME_ENV_FILE="${MATH_AGENT_RUNTIME_ENV_FILE:-${ROOT_DIR}/.env.runtime}"
SOURCE_ENV_FILE="${MATH_AGENT_SOURCE_ENV_FILE-${ROOT_DIR}/backend/.env}"
RUNTIME_TOOLS_IMAGE="${MATH_AGENT_RUNTIME_TOOLS_IMAGE:-math-agent-runtime-tools:local}"
RUNTIME_TOOLS_DOCKERFILE="${ROOT_DIR}/scripts/runtime-tools.Dockerfile"
LEGACY_STORAGE_DIR="${MATH_AGENT_LEGACY_STORAGE_DIR:-${ROOT_DIR}/backend/storage}"
STORAGE_VOLUME="${MATH_AGENT_STORAGE_VOLUME:-math-agent-storage-data}"
DOCKER_READY_TIMEOUT_SECONDS="${MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS:-180}"
DOCKER_READY_POLL_SECONDS="${MATH_AGENT_DOCKER_READY_POLL_SECONDS:-2}"

usage() {
  echo "用法: $0 {doctor|migrate-storage|start|dev|stop|status|logs}" >&2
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

run_storage_tool() {
  local target_mode=${1}
  local storage_command=${2}
  shift 2
  local volume_mount="type=volume,source=${STORAGE_VOLUME},target=/target"
  local source_mount
  if [[ "${target_mode}" == "readonly" ]]; then
    volume_mount="${volume_mount},readonly"
  fi
  if [[ -d "${LEGACY_STORAGE_DIR}" ]]; then
    source_mount="type=bind,source=${LEGACY_STORAGE_DIR},target=/source,readonly"
  else
    source_mount="type=tmpfs,target=/source,readonly"
  fi
  docker run --rm \
    --mount "${source_mount}" \
    --mount "${volume_mount}" \
    --entrypoint python \
    "${RUNTIME_TOOLS_IMAGE}" \
    /opt/math-agent/runtime_storage.py \
    "${storage_command}" \
    --source /source \
    --target /target \
    "$@"
}

ensure_storage_volume() {
  docker volume create "${STORAGE_VOLUME}" >/dev/null
}

migrate_storage() {
  mkdir -p "${LEGACY_STORAGE_DIR}"
  ensure_storage_volume
  run_storage_tool writable migrate --target-uid 10001 --target-gid 10001
}

storage_migration_is_ready() {
  local source_has_entries=0
  if [[ -d "${LEGACY_STORAGE_DIR}" ]] \
    && [[ -n "$(find "${LEGACY_STORAGE_DIR}" -mindepth 1 -print -quit 2>/dev/null)" ]]; then
    source_has_entries=1
  fi
  if ! docker volume inspect "${STORAGE_VOLUME}" >/dev/null 2>&1; then
    (( source_has_entries == 0 ))
    return
  fi
  run_storage_tool readonly check >/dev/null 2>&1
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
  doctor_check "runtime storage" storage_migration_is_ready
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
  doctor|migrate-storage|start|dev|stop|status|logs)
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
  migrate-storage)
    validate_wait_settings
    wait_for_docker
    build_runtime_tools
    migrate_storage
    ;;
  start)
    validate_wait_settings
    wait_for_docker
    build_runtime_tools
    initialize_runtime
    run_doctor
    migrate_storage
    warn_for_lan_binding
    "${compose_base[@]}" up -d --build --pull missing --remove-orphans
    ;;
  dev)
    validate_wait_settings
    wait_for_docker
    build_runtime_tools
    initialize_runtime
    run_doctor
    migrate_storage
    warn_for_lan_binding
    dev_compose=(
      "${compose_base[@]}"
      -f "${ROOT_DIR}/compose.dev.yml"
    )
    "${dev_compose[@]}" up -d --build --pull missing --remove-orphans
    exec "${dev_compose[@]}" watch --no-up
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
