# Relay — Distributed ML Inference Platform

Relay is a Go and Python model serving project for deploying versioned ONNX models on Kubernetes. It starts with a sentiment API for product feedback. The project will measure how batching, routing, autoscaling and controlled rollouts affect the number of timely predictions, observed availability and cost.

## Start here

- [Ten-stage build walkthrough](docs/stages/01-contract-and-benchmark-design.md)
- [Prediction API and error contract](api/README.md)
- [Pinned model and synthetic fixtures](fixtures/sentiment/README.md)
- [Benchmark workload and usage](benchmarks/README.md)
- [CPU worker build and verification](worker/README.md)
- [Go gateway and gRPC serving](gateway/README.md)
- [Measured Stage 3 unbatched baseline](benchmarks/stage3-arm64/README.md)
- [Deadline-aware batching](batcher/README.md)
- [Measured Stage 4 comparison](benchmarks/stage4-arm64/README.md)

Stages 1–4 are complete. The Go gateway serves a pinned ONNX model over gRPC with an optional deadline-aware scheduler. The measured comparison keeps the Stage 3 direct route and a same-image size-one control. Stage 5 adds routing across worker replicas.

## Validate Stage 1

Use Python 3.12 or later and k6 2.4.0.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python tests/k6_smoke.py
```

The k6 smoke test uses a local HTTP stub to verify that the harness accepts a valid result and rejects a mismatched serving version. Use the worker guide to exercise the real ONNX model.
