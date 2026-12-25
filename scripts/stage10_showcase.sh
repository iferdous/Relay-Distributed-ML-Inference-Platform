#!/usr/bin/env bash
# Run the Stage 10 local sequence against a warmed Relay kind lab.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:?pass a new output directory under .relay/stage10/}"
python_bin="${PYTHON:-python3}"
export PYTHONPATH="$PWD"
case "$out" in .relay/stage10/*) ;; *) echo "Use .relay/stage10/<run-id> for raw evidence" >&2; exit 1 ;; esac
mkdir -p "$out"
if [ "${RELAY_SKIP_CAPACITY:-0}" != 1 ]; then
  "$python_bin" scripts/run_stage10.py "$out/capacity"
fi
"$python_bin" scripts/stage10_reliability.py "$out/reliability"
"$python_bin" scripts/stage8_live.py fault "$out/release"
"$python_bin" scripts/stage9_replay.py "$out/drift"
"$python_bin" scripts/stage8_finish.py
"$python_bin" scripts/audit_stage8.py "$out/release" > "$out/release/audit.json"
"$python_bin" scripts/audit_stage9.py "$out/drift/run.json" > "$out/drift/audit.json"
if [ -d "$out/capacity" ]; then
  "$python_bin" scripts/audit_stage10.py "$out" "$out/published"
fi
