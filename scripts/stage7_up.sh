#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
relay_lab="$PWD/.relay/stage7"
relay_kind="${RELAY_KIND:-kind}"
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
mkdir -p "$relay_lab"
test -s "$KUBECONFIG"
if [ "${RELAY_SKIP_BUILD:-0}" != 1 ]; then
  docker build -f worker/Dockerfile -t relay-worker:stage7 .
  docker build -f registry/Dockerfile -t relay-registry:stage7 .
  docker build -f gateway/Dockerfile -t relay-gateway:stage7 .
fi
"$relay_kind" load docker-image relay-worker:stage7 relay-registry:stage7 relay-gateway:stage7 --name relay-stage6
kubectl --context kind-relay-stage6 -n relay-stage6 patch deploy/relay-registry --type=strategic -p '{
  "spec":{"template":{"spec":{"containers":[{"name":"controller","image":"relay-registry:stage7","env":[
    {"name":"RELAY_WORKER_IMAGE","value":"relay-worker:stage7"},
    {"name":"RELAY_TOOLS_IMAGE","value":"relay-registry:stage7"}
  ]}]}}}}'
kubectl --context kind-relay-stage6 -n relay-stage6 set image deploy/relay-operator operator=relay-registry:stage7
kubectl --context kind-relay-stage6 -n relay-stage6 set image deploy/relay-gateway gateway=relay-gateway:stage7
for relay_dep in relay-registry relay-operator relay-gateway; do
  kubectl --context kind-relay-stage6 -n relay-stage6 rollout status "deploy/$relay_dep" --timeout=180s
done
if [ ! -f "$relay_lab/keda-2.21.0.yaml" ]; then
  curl -fLsS --retry 3 https://github.com/kedacore/keda/releases/download/v2.21.0/keda-2.21.0.yaml -o "$relay_lab/keda-2.21.0.yaml"
fi
printf '%s  %s\n' b43c89ffeef81722d7e2dd2c079d74789767a0f89cae1336cff784994814f6d7 "$relay_lab/keda-2.21.0.yaml" | shasum -a 256 -c -
kubectl --context kind-relay-stage6 apply --server-side -f "$relay_lab/keda-2.21.0.yaml"
kubectl --context kind-relay-stage6 -n keda rollout status deploy --timeout=180s
kubectl --context kind-relay-stage6 wait --for=condition=Available apiservice/v1beta1.external.metrics.k8s.io --timeout=90s
kubectl --context kind-relay-stage6 apply --server-side -f deploy/stage7/monitoring.yaml
for relay_dep in relay-prometheus relay-kube-state-metrics; do
  kubectl --context kind-relay-stage6 -n relay-stage6 rollout status "deploy/$relay_dep" --timeout=150s
done
