#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
relay_lab="$PWD/.relay/stage6"
relay_kind="${RELAY_KIND:-kind}"
relay_python="${PYTHON:-python3}"
export KUBECONFIG="$relay_lab/kubeconfig"
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$relay_lab"
if ! "$relay_kind" get clusters | grep -qx relay-stage6; then
  "$relay_kind" create cluster --name relay-stage6 --kubeconfig "$KUBECONFIG" \
    --image kindest/node:v1.35.8@sha256:07b2536e30b803ed61d1677a79df6115f798ce64c80f9e22f6ed45afd09323c0 --wait 120s
fi

# Do not write an empty routing ConfigMap over an existing controller snapshot.
if ! kubectl --context kind-relay-stage6 get namespace relay-stage6 >/dev/null 2>&1; then
  kubectl --context kind-relay-stage6 apply --server-side -f deploy/stage6/base.yaml
fi
(
  umask 077
  if [ ! -s "$relay_lab/secrets.json" ]; then
    "$relay_python" scripts/stage6_secrets.py > "$relay_lab/secrets.json"
  fi
)
kubectl --context kind-relay-stage6 apply --server-side -f "$relay_lab/secrets.json"
kubectl --context kind-relay-stage6 apply --server-side -f deploy/stage6/storage.yaml

if [ "${RELAY_SKIP_BUILD:-0}" != 1 ]; then
  docker build -f worker/Dockerfile -t relay-worker:stage6 .
  docker build -f registry/Dockerfile -t relay-registry:stage6 .
  docker build -f gateway/Dockerfile -t relay-gateway:stage6 .
fi
"$relay_kind" load docker-image relay-worker:stage6 relay-registry:stage6 relay-gateway:stage6 --name relay-stage6
kubectl --context kind-relay-stage6 apply --server-side -f deploy/stage6/serving.yaml
for relay_dependency in statefulset/relay-postgres statefulset/relay-artifacts deploy/relay-operator deploy/relay-registry; do
  kubectl --context kind-relay-stage6 -n relay-stage6 rollout status "$relay_dependency" --timeout=180s
done
