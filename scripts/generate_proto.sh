#!/usr/bin/env bash
set -euo pipefail

export GOBIN="${GOBIN:-$PWD/.relay/tools/proto}"
go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.12
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.6.2
export PATH="$GOBIN:$PATH"

module=github.com/iferdous/Relay-Distributed-ML-Inference-Platform
"${PYTHON:-python3}" -m grpc_tools.protoc -I proto \
  --python_out=. --grpc_python_out=. \
  --go_out=. --go_opt="module=$module" \
  --go-grpc_out=. --go-grpc_opt="module=$module" \
  proto/relay/v1/inference.proto
