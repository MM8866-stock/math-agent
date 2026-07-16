#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
SERVICE_SCRIPT="${ROOT_DIR}/scripts/dev-services.sh"
LABEL="com.math-agent.compose"
DOMAIN="gui/$(id -u)"
TARGET="${DOMAIN}/${LABEL}"
LAUNCH_AGENT_DIR="${HOME}/Library/LaunchAgents"
PLIST_PATH="${LAUNCH_AGENT_DIR}/${LABEL}.plist"
LOG_DIR="${HOME}/Library/Logs/math-agent"
LAUNCH_PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/Applications/Docker.app/Contents/Resources/bin"

usage() {
  echo "用法: $0 {install|status|restart|uninstall|--print-plist}" >&2
}

xml_escape() {
  local value=${1}
  value=${value//&/&amp;}
  value=${value//</&lt;}
  value=${value//>/&gt;}
  value=${value//\"/&quot;}
  value=${value//\'/&apos;}
  printf '%s' "${value}"
}

print_plist() {
  local escaped_label escaped_root escaped_service escaped_log_dir escaped_path
  escaped_label="$(xml_escape "${LABEL}")"
  escaped_root="$(xml_escape "${ROOT_DIR}")"
  escaped_service="$(xml_escape "${SERVICE_SCRIPT}")"
  escaped_log_dir="$(xml_escape "${LOG_DIR}")"
  escaped_path="$(xml_escape "${LAUNCH_PATH}")"
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${escaped_label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${escaped_service}</string>
    <string>start</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${escaped_root}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${escaped_path}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>ThrottleInterval</key>
  <integer>30</integer>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>${escaped_log_dir}/compose.out.log</string>
  <key>StandardErrorPath</key>
  <string>${escaped_log_dir}/compose.err.log</string>
</dict>
</plist>
EOF
}

require_macos() {
  if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "此命令仅支持 macOS。" >&2
    exit 1
  fi
}

install_agent() {
  require_macos
  mkdir -p "${LAUNCH_AGENT_DIR}" "${LOG_DIR}"
  local temporary_plist
  temporary_plist="$(mktemp "${PLIST_PATH}.tmp.XXXXXX")"
  trap 'if [[ -n "${temporary_plist-}" && -e "${temporary_plist}" ]]; then rm "${temporary_plist}"; fi' EXIT
  print_plist >"${temporary_plist}"
  plutil -lint "${temporary_plist}" >/dev/null
  chmod 600 "${temporary_plist}"
  mv "${temporary_plist}" "${PLIST_PATH}"
  temporary_plist=""

  if launchctl print "${TARGET}" >/dev/null 2>&1; then
    launchctl bootout "${DOMAIN}" "${PLIST_PATH}"
  fi
  launchctl bootstrap "${DOMAIN}" "${PLIST_PATH}"
  launchctl print "${TARGET}"
}

status_agent() {
  require_macos
  launchctl print "${TARGET}"
}

restart_agent() {
  require_macos
  launchctl kickstart -k "${TARGET}"
  launchctl print "${TARGET}"
}

uninstall_agent() {
  require_macos
  if launchctl print "${TARGET}" >/dev/null 2>&1; then
    launchctl bootout "${DOMAIN}" "${PLIST_PATH}"
  fi
  if [[ -e "${PLIST_PATH}" ]]; then
    rm "${PLIST_PATH}"
  fi
}

case "${1-}" in
  install)
    install_agent
    ;;
  status)
    status_agent
    ;;
  restart)
    restart_agent
    ;;
  uninstall)
    uninstall_agent
    ;;
  --print-plist)
    print_plist
    ;;
  *)
    usage
    exit 64
    ;;
esac
