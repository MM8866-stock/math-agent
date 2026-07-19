#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
BACKEND_ENV_FILE="${MATH_AGENT_BACKEND_ENV_FILE:-${ROOT_DIR}/backend/.env}"
NATIVE_ENV_SCRIPT="${MATH_AGENT_NATIVE_ENV_SCRIPT:-${ROOT_DIR}/scripts/native-env.sh}"
PYTHON_BIN="${MATH_AGENT_PYTHON:-python3.14}"
STORAGE_VOLUME="${MATH_AGENT_STORAGE_VOLUME:-math-agent-storage-data}"
STORAGE_DIR="${MATH_AGENT_STORAGE_DIR:-${ROOT_DIR}/backend/storage}"
RUNTIME_STORAGE_SCRIPT="${ROOT_DIR}/scripts/runtime_storage.py"
RUNTIME_TOOLS_IMAGE="${MATH_AGENT_RUNTIME_TOOLS_IMAGE:-math-agent-runtime-tools:local}"
RUNTIME_TOOLS_DOCKERFILE="${ROOT_DIR}/scripts/runtime-tools.Dockerfile"
DOCKER_READY_TIMEOUT_SECONDS="${MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS:-180}"
DOCKER_READY_POLL_SECONDS="${MATH_AGENT_DOCKER_READY_POLL_SECONDS:-2}"

usage() {
  echo "用法: $0 {doctor|init-env|bootstrap|export-storage|start|stop|status|logs}" >&2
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

ensure_storage_target() {
  if [[ -L "${STORAGE_DIR}" ]]; then
    echo "backend/storage 不能是符号链接。" >&2
    return 1
  fi
  if [[ ! -e "${STORAGE_DIR}" ]]; then
    mkdir -p -- "${STORAGE_DIR}"
  fi
  if [[ ! -d "${STORAGE_DIR}" ]]; then
    echo "backend/storage 必须是目录。" >&2
    return 1
  fi
}

local_storage_status() {
  local source_arguments=()
  if docker inspect --type volume "${STORAGE_VOLUME}" >/dev/null 2>&1; then
    source_arguments+=(--source-available)
  fi
  "${PYTHON_BIN}" "${RUNTIME_STORAGE_SCRIPT}" local-status \
    --target "${STORAGE_DIR}" \
    "${source_arguments[@]}"
}

ensure_storage_ready() {
  local status
  if ! status="$(local_storage_status)"; then
    echo "本机 storage 状态冲突；请先检查 backend/storage。" >&2
    return 1
  fi

  case "${status}" in
    action=ready\ *|action=no_data\ *)
      ;;
    action=export_required\ *)
      echo "现有 storage 卷尚未导出；请先执行 ./scripts/dev-services.sh export-storage。" >&2
      return 1
      ;;
    *)
      echo "无法确认本机 storage 状态；请先检查 backend/storage。" >&2
      return 1
      ;;
  esac
}

export_storage() {
  ensure_storage_target
  if ! docker volume inspect "${STORAGE_VOLUME}" >/dev/null 2>&1; then
    echo "未找到现有 storage 数据卷；未创建新卷。" >&2
    return 1
  fi

  docker build \
    --file "${RUNTIME_TOOLS_DOCKERFILE}" \
    --tag "${RUNTIME_TOOLS_IMAGE}" \
    "${ROOT_DIR}"
  docker run --rm \
    --user "$(id -u):$(id -g)" \
    --mount "type=volume,source=${STORAGE_VOLUME},target=/source,readonly" \
    --mount "type=bind,source=${STORAGE_DIR},target=/target" \
    --entrypoint python \
    "${RUNTIME_TOOLS_IMAGE}" \
    /opt/math-agent/runtime_storage.py export \
    --source /source \
    --target /target
}

compose_base=(
  docker compose
  --env-file "${BACKEND_ENV_FILE}"
  -f "${ROOT_DIR}/compose.yml"
)

command_name="${1-}"
case "${command_name}" in
  doctor|init-env|bootstrap|export-storage|start|stop|status|logs)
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
  export-storage)
    validate_wait_settings
    wait_for_docker
    export_storage
    ;;
  start)
    validate_wait_settings
    wait_for_docker
    ensure_backend_env
    ensure_storage_target
    ensure_storage_ready
    "${compose_base[@]}" config --quiet
    "${compose_base[@]}" up -d --wait db redis
    "${NATIVE_ENV_SCRIPT}" doctor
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
