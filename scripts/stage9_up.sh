#!/usr/bin/env bash
# Upgrade the existing dedicated kind lab. Other Kubernetes contexts are untouched.
set -euo pipefail
cd "$(dirname "$0")/.."
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
lab=(kubectl --context kind-relay-stage6 -n relay-stage6)
kind_bin="${RELAY_KIND:-kind}"
tag="stage9-$(git rev-parse --short HEAD)"
docker build -f gateway/Dockerfile -t "relay-gateway:$tag" .
"$kind_bin" load docker-image "relay-gateway:$tag" --name relay-stage6
# Set the image and opt-in argument together to avoid a rollout with an old binary.
patch=$(python3 - "$tag" <<'PY'
import json,sys
print(json.dumps({"spec":{"template":{"spec":{"containers":[{"name":"gateway",
    "image":"relay-gateway:"+sys.argv[1],
    "args":["--listen=0.0.0.0:8080","--metrics-listen=0.0.0.0:9090",
            "--kubernetes-namespace=relay-stage6","--batch-size=4","--batch-slots=4",
            "--routing-log-attempts=true","--drift"]}]}}}}))
PY
)
"${lab[@]}" patch deploy/relay-gateway --type=strategic -p "$patch"
"${lab[@]}" rollout status deploy/relay-gateway --timeout=150s
