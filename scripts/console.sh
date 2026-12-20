#!/usr/bin/env bash
# Start the observer against the dedicated local kind lab. Ctrl-C closes its forwards.
set -euo pipefail
cd "$(dirname "$0")/.."
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
lab=(kubectl --context kind-relay-stage6 -n relay-stage6)
mkdir -p .relay/console
npm --prefix dashboard ci --ignore-scripts --cache "$PWD/.relay/cache/npm"
npm --prefix dashboard run build
pids=()
cleanup() { for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done; }
trap cleanup EXIT
trap 'exit 130' INT TERM
for spec in "relay-gateway 18080:8080" "relay-prometheus 19090:9090"; do
  read -r service ports <<< "$spec"
  "${lab[@]}" port-forward --address 127.0.0.1 "svc/$service" "$ports" >".relay/console/$service.log" 2>&1 &
  pids+=("$!")
  for attempt in {1..50}; do
    kill -0 "$!" || { cat ".relay/console/$service.log"; exit 1; }
    if grep -q 'Forwarding from' ".relay/console/$service.log"; then break; fi
    sleep .1
  done
  grep -q 'Forwarding from' ".relay/console/$service.log"
done
echo "Relay console at http://127.0.0.1:8170"
python3 dashboard/server.py &
pids+=("$!")
wait "$!"
