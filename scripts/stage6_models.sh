#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
relay_python="${PYTHON:-python3}"
export PYTHONDONTWRITEBYTECODE=1
mkdir -p .relay/stage6
"$relay_python" -m worker.bundle --dest .relay/models/sentiment-v1
"$relay_python" -m worker.bundle --manifest fixtures/embedding/manifest.json --dest .relay/models/embedding-v1
"$relay_python" -m scripts.stage6_pack --bundle .relay/models/sentiment-v1 \
  --manifest fixtures/sentiment/manifest.json --output .relay/stage6/sentiment.tar
"$relay_python" -m scripts.stage6_pack --bundle .relay/models/embedding-v1 \
  --manifest fixtures/embedding/manifest.json --output .relay/stage6/embedding.tar
"$relay_python" -m scripts.stage6_pack --bundle .relay/models/embedding-v1 \
  --manifest fixtures/embedding/manifest.json --output .relay/stage6/invalid-embedding.tar --invalid-onnx
