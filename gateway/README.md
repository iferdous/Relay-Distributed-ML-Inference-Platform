# Stage 3 — Go gateway and gRPC worker

Relay serves the public Stage 1 API through Go at `POST /v1/models/sentiment/predict`. Go assigns a request ID, validates the body, pins `sentiment/v1`, and propagates the effective deadline to one long-lived worker gRPC channel. The reference deployment sends one request per RPC. It returns explicit overload when its bounded admission or worker slot is full.

The Compose stack publishes gateway HTTP and both Prometheus endpoints on loopback. The worker's gRPC port stays on the private Compose network. An optional `--api-token-file` enables bearer authentication on the prediction route. The reference lab uses loopback isolation and leaves it unset.

## Start the stack

```sh
python3 -m worker.bundle --dest .relay/models/sentiment-v1
docker compose up -d --build --wait
python3 scripts/stage3_smoke.py http://127.0.0.1:8080
```

- Gateway readiness at `8080/readyz` reports the worker's gRPC health.
- Gateway metrics at `9090/metrics` describe validated demand, admission, outcomes, and latency.
- Worker metrics at `9091/metrics` report warmup, active inference, and execution phases.
- Use `docker compose down` to stop the reference stack.

## Measure the comparison control

With k6 2.4.0 on PATH, run `python3 scripts/run_stage3_baseline.py`. The reference sits at distinct loopback ports that can be overridden with the `RELAY_*_PORT` Compose variables. If you override a port, also set the corresponding benchmark URL environment variable as documented in [the benchmark guide](../benchmarks/README.md). Raw k6 metrics and Prometheus snapshots are saved under `.relay/stage3-baseline/`.

Replica mode accepts a static set through `--workers`. See the [Stage 5 routing guide](../routing/README.md) for readiness, overload and retry behavior.
