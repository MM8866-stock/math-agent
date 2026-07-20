#!/usr/bin/env bash
# 受限组卷网真实验收：在本机终端（非 Cursor 沙箱）执行。
# 前置：db/redis 已起；backend uvicorn :8000；celery worker 已起。
set -euo pipefail

API_BASE="${MATH_AGENT_API_BASE:-http://127.0.0.1:8000/api/v1}"
SOURCE_URL="${MATH_AGENT_ZJW_SOURCE_URL:-https://zujuan.xkw.com/gzsx/shijuan/jdcs/a310000y2026}"
POLL_SECONDS="${MATH_AGENT_ZJW_POLL_SECONDS:-10}"
MAX_POLLS="${MATH_AGENT_ZJW_MAX_POLLS:-48}"

echo "health: $(curl -sS -m 5 "${API_BASE}/health")"
if python3 -c "import socket; print(socket.getaddrinfo('zujuan.xkw.com', 443)[0][4][0])" 2>/dev/null; then
  echo "dns: ok"
else
  echo "dns: failed — 当前环境无法解析组卷网，请换本机终端执行。" >&2
  exit 2
fi

PAYLOAD="$(
  SOURCE_URL="${SOURCE_URL}" python3 - <<'PY'
import json
import os

print(
    json.dumps(
        {
            "urls": [os.environ["SOURCE_URL"]],
            "subject": "math",
            "auto_paginate": True,
            "max_pages": 2,
            "max_new_papers": 3,
            "request_interval_min_seconds": 10,
            "request_interval_max_seconds": 20,
        }
    )
)
PY
)"

RESP="$(curl -sS -m 30 -X POST "${API_BASE}/imports/zjw-batches" \
  -H 'Content-Type: application/json' \
  -d "${PAYLOAD}")"
echo "create: ${RESP}"
BATCH_ID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["batch_id"])' "${RESP}")"
echo "batch_id=${BATCH_ID}"

for ((index = 1; index <= MAX_POLLS; index++)); do
  sleep "${POLL_SECONDS}"
  STATE="$(curl -sS -m 20 "${API_BASE}/imports/batches/${BATCH_ID}")"
  if STATE="${STATE}" INDEX="${index}" POLL_SECONDS="${POLL_SECONDS}" python3 - <<'PY'
import json
import os
import sys

state = json.loads(os.environ["STATE"])
elapsed = int(os.environ["INDEX"]) * int(os.environ["POLL_SECONDS"])
print(
    f"t={elapsed}s",
    f"status={state.get('status')}",
    f"scanned={state.get('scanned_pages')}",
    f"discovered={state.get('discovered')}",
    f"new={state.get('new')}",
    f"skipped={state.get('skipped')}",
    f"restricted={state.get('restricted')}",
    f"reason={state.get('reason')}",
)
if state.get("status") in {"completed", "paused", "failed", "cancelled"}:
    print(json.dumps(state, ensure_ascii=False, indent=2))
    sys.exit(0)
sys.exit(1)
PY
  then
    echo "terminal batch_id=${BATCH_ID}"
    exit 0
  fi
done

echo "timeout waiting for terminal batch status batch_id=${BATCH_ID}" >&2
exit 1
