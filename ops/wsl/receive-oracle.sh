#!/usr/bin/env bash
# Dedicated restricted SSH command. Only the locally installed receiver runs.
set -euo pipefail
cd "$HOME/mathagent-migration/deployment"
case "${SSH_ORIGINAL_COMMAND:-}" in
  'mathagent-receive plan'|'mathagent-receive run'|'mathagent-receive audit') ;;
  *) exit 64 ;;
esac
program=$(base64 -w0 mac-release/data.py)
exec flock -w 600 production.lock sudo -n docker exec -i -e MATH_SYNC_TARGET=oracle \
  mathagent-node-api-1 python -B -c "import base64;exec(base64.b64decode('$program'))" receive "${SSH_ORIGINAL_COMMAND##* }"
