#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
lab=(kubectl --context kind-relay-stage6 -n relay-stage6)
kind_bin="${RELAY_KIND:-kind}"
tag="stage8-$(git rev-parse --short HEAD)"
docker build -f gateway/Dockerfile -t "relay-gateway:$tag" .
docker build -f registry/Dockerfile -t "relay-registry:$tag" .
"$kind_bin" load docker-image "relay-gateway:$tag" "relay-registry:$tag" --name relay-stage6
# Upgrade all readers before publishing the first weighted snapshot.
"${lab[@]}" set image deploy/relay-gateway "gateway=relay-gateway:$tag"
"${lab[@]}" rollout status deploy/relay-gateway --timeout=150s
"${lab[@]}" set image deploy/relay-registry "controller=relay-registry:$tag"
"${lab[@]}" rollout status deploy/relay-registry --timeout=150s
"${lab[@]}" set image deploy/relay-operator "operator=relay-registry:$tag"
"${lab[@]}" rollout status deploy/relay-operator --timeout=150s
"${lab[@]}" exec deploy/relay-operator -- /relayctl migrate

if "${lab[@]}" get deploy relay-prometheus >/dev/null 2>&1; then
  "${lab[@]}" apply --server-side -f deploy/stage7/monitoring.yaml
  "${lab[@]}" rollout restart deploy/relay-prometheus
  "${lab[@]}" rollout status deploy/relay-prometheus --timeout=120s
fi
