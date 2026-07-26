# shellcheck shell=bash
# 公共 Docker 就绪等待逻辑，由 dev-services / integration-services source。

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
