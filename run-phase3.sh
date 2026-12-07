#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if ! docker image inspect job-agent-scorer:phase3 >/dev/null 2>&1; then
  echo "Build the fixed sandbox image first; see README." >&2; exit 1
fi
origin="${JOB_AGENT_ANALYST_ORIGIN:-http://127.0.0.1:19303}"
[[ "$origin" == 'http://127.0.0.1:19303' ]] || { echo "Use the documented loopback analyst port." >&2; exit 1; }
export JOB_AGENT_ANALYST_ORIGIN="$origin"
.venv/bin/python -m uvicorn jobagent.analyst.service:app --host 127.0.0.1 --port 19303 &
analyst=$!
api=
stop(){ if [[ -n "$api" ]]; then kill "$api" 2>/dev/null || true; fi; kill "$analyst" 2>/dev/null || true; }
trap stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
ready=0
for _ in {1..50}; do
  kill -0 "$analyst" 2>/dev/null || exit 1
  if curl -fsS "$origin/.well-known/agent-card.json" >/dev/null 2>&1; then ready=1; break; fi
  sleep .1
done
[[ "$ready" == 1 ]] || { echo "Analyst did not become ready." >&2; exit 1; }
.venv/bin/python -m uvicorn jobagent.api.app:app --host 127.0.0.1 --port 19302 &
api=$!
wait "$api"
