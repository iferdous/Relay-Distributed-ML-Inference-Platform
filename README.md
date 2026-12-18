# Relay — Distributed ML Inference Platform

Relay is a Go and Python model serving project for deploying versioned ONNX models on Kubernetes. It starts with a sentiment API for product feedback. The project will measure how batching, routing, autoscaling and controlled rollouts affect the number of timely predictions, observed availability and cost.

## Start here

- [Ten-stage build walkthrough](docs/stages/01-contract-and-benchmark-design.md)
- [Prediction API and error contract](api/README.md)
- [Pinned model and synthetic fixtures](fixtures/sentiment/README.md)
- [Benchmark workload and usage](benchmarks/README.md)
- [CPU worker build and verification](worker/README.md)

Stages 1 and 2 are complete. The Dockerized CPU worker serves the pinned sentiment model and passed golden, invalid-input, corruption, and lifecycle checks. The benchmark targets remain provisional until the Stage 3 gateway pilot.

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
