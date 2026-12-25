# Relay

Relay is a distributed ML inference platform engineered for efficient model serving through deadline-aware request batching, replica-aware routing, fault recovery, and Kubernetes-native model deployment.

[![Serving CI](https://github.com/iferdous/Relay-Distributed-ML-Inference-Platform/actions/workflows/stage6.yml/badge.svg)](https://github.com/iferdous/Relay-Distributed-ML-Inference-Platform/actions/workflows/stage6.yml) [![Autoscaling CI](https://github.com/iferdous/Relay-Distributed-ML-Inference-Platform/actions/workflows/stage7.yml/badge.svg)](https://github.com/iferdous/Relay-Distributed-ML-Inference-Platform/actions/workflows/stage7.yml) [![Runtime](https://img.shields.io/badge/runtime-ONNX_CPU-384569)](worker/README.md)

[Quick start](#quick-start) · [Architecture](docs/architecture.md) · [Final benchmark](benchmarks/stage10/README.md) · [Operator demo](deploy/stage10/README.md)

Across three matched final traces, autoscaling used **28.5% fewer desired replica-seconds**. Fixed capacity delivered **8.36 median timely predictions/s** against **7.35** on HPA. The modeled whole-node cost per million timely predictions rose with HPA on this workload. [Final measurements](benchmarks/stage10/README.md)

## Demonstration

[![Relay console showing the final paired benchmark](benchmarks/stage10/console.png)](benchmarks/stage10/console-walkthrough.gif)

Explore the measured comparison under **Benchmark lab → Final study**. The recorded view works with Docker stopped. Use the [live demo runbook](deploy/stage10/README.md) to exercise both models, recovery, canary rollback, and drift in the local lab.

## Performance highlights

| Local ARM64 experiment | Observed outcome | Scope |
|---|---|---|
| Three final capacity pairs | **8.36 vs. 7.35 timely/s**, fixed four vs. HPA | Medians across matched workload repeats. Fixed passed 1/3 full-trace gates and HPA passed 0/3. [Final capacity and cost](benchmarks/stage10/README.md) |
| Detect an input distribution shift | **44.0 s** to alert after truncation rose from 0% to 100% | Two consecutive eligible windows, plus the collection grace period. [Drift replay](benchmarks/stage9/README.md) |
| Revert a promoted release | **3.04 s and 3.20 s** to confirm v1 on the two gateways | Live embedding requests after a 25% canary and full promotion. [Stage 8 evidence](benchmarks/stage8/README.md) |
| Abrupt worker loss during inference | **121/121 HTTP 200**, two items retried, loss detected in 187 ms | Two warm replicas, 6 requests/s, 20 seconds. Only 87 responses met 250 ms. [Incident timeline](benchmarks/stage5-arm64/recovery.md) |
| Fixed four vs. autoscaled one to four | **45.5% fewer ready-replica seconds**, 943 vs. 610 timely predictions | One matched 208-second trace. Both missed the peak target. [Autoscaling report](benchmarks/stage7/README.md) |
| Deadline-aware batching | At 15 offered/s, **10.03–12.00 timely/s** vs. **13.17–13.90** with batch cap one | Same scheduler and CPU worker. Formation and capacity waits consumed the available budget. [Batching report](benchmarks/stage4-arm64/README.md) |

## Core capabilities

- Serve sentiment labels and 384-dimensional normalized embeddings over one HTTP contract.
- Pin a release at admission, bound queued items and bytes, and dispatch compatible FIFO prefixes over gRPC.
- Select warm replicas by round robin or least outstanding work. Limit retries with time, attempt and credit budgets.
- Register immutable model bundles, reconcile versioned Deployments, discover ready pods and scale sentiment workers from measured load.

## System architecture

```mermaid
flowchart LR
 subgraph Data["Inference data plane"]
 C[Client] --> G[Go gateway] --> Q[Bounded scheduler] --> R[Replica pool]
 R -->|gRPC| W[Python workers / ONNX CPU]
 end
 subgraph Control["Control plane"]
 O[relayctl] --> DB[(PostgreSQL)]
 O --> S[(S3 artifacts)]
 DB --> K[Reconciler] --> D[Worker Deployment]
 K --> M[Stable route ConfigMap]
 P[Prometheus] --> A[KEDA / HPA] --> D
 end
 S -->|verified init| W
 D --> E[EndpointSlices] --> G
 M --> G
 G -->|metrics| P
 W -->|metrics| P
```

## Request lifecycle

The gateway validates the input and pins a release using the current routing revision. The scheduler groups items by model, version, schema and tensor width. A reservation holds a compatible worker slot while Python tokenizes and executes the ONNX graph. Go checks reply identity and output before delivering each result under the original deadline. [Implementation diagrams](docs/architecture.md)

## Quick start

Install Python 3.12+ and Docker with Compose. Allow network access for the first verified model download and image build. Run from the repository root.

```sh
git clone https://github.com/iferdous/Relay-Distributed-ML-Inference-Platform.git
cd Relay-Distributed-ML-Inference-Platform
python3 -m worker.bundle --dest .relay/models/sentiment-v1
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:8080/readyz
```

## API usage

```sh
curl -sS http://127.0.0.1:8080/v1/models/sentiment/predict \
  -H 'Content-Type: application/json' -d '{"text":"The service was excellent."}'
docker compose down
```

The JSON response includes the request ID, selected model/version and prediction. Use the Kubernetes lab for the embedding route and automatic discovery. [HTTP contract](api/README.md) · [Protobuf](proto/README.md) · [Dashboard setup and cleanup](docs/demo.md)

## Benchmark results and methodology

Goodput counts verified predictions received within 250 ms per measurement second. The separate 400 ms serving deadline bounds how long the gateway waits. Fast 429s can lower client p95 while goodput collapses. The experiments use pinned CPU models, synthetic input replay, open-arrival k6 traffic and a generator sharing the host with Docker. [Charts, reproduction and trial conditions](docs/performance.md)

## Engineering decisions and tradeoffs

Go owns admission, timers and gRPC reservations. Python owns model adapters and native inference. Version pinning keeps retries compatible. Gateway-local reservations avoid a distributed lock on the hot path, so multiple gateways can contend for the same slot. A worker independently enforces capacity. [Scheduler](batcher/README.md) · [Routing](routing/README.md)

## Reliability and failure recovery

Overload returns 429, unavailable capacity 503 and expired deadlines 504. Readiness follows compatible warm capacity. A database outage blocks registry writes while known routes continue serving. Losing Kubernetes discovery allows a bounded cache window before the gateway fails closed. The observed rollout served 120/120 requests. A separate post-restore sample served 15/16. [Lifecycle and restore evidence](benchmarks/stage6-kind/README.md)

## Technology stack

Go, Python, gRPC and ONNX Runtime serve requests. PostgreSQL and SeaweedFS persist metadata and artifacts. Kubernetes, KEDA, Prometheus and Grafana handle deployment, scaling and telemetry. Docker Compose provides the smaller reference topology. k6 measures the client path.

## Project structure

| Directory | Responsibility |
|---|---|
| `gateway/`, `batcher/`, `routing/` | Public ingress, formation and replica reservations |
| `worker/`, `proto/`, `fixtures/` | Execution, wire contract and pinned inputs |
| `registry/`, `cluster/`, `cmd/` | Release reconciliation, discovery and binaries |
| `deploy/`, `scripts/` | Local environments, experiments and verification |
| `benchmarks/`, `dashboard/` | Raw evidence, plots and local developer console |

## Development roadmap

All ten stages are complete. The [final cost and reliability study](benchmarks/stage10/README.md) quantifies the trade-offs between fully warm capacity and autoscaling. It reports observed local outcomes and separately modeled public-rate cost.

## Detailed documentation

[Stage walkthroughs](docs/stages/) · [Repository audit](docs/audit.md) · [Verification and fresh control](docs/showcase.md) · [Portfolio notes](docs/portfolio.md) · [Workload](benchmarks/README.md) · [Model provenance](fixtures/sentiment/README.md) · [Python worker](worker/README.md) · [Go gateway](gateway/README.md) · [Unbatched baseline](benchmarks/stage3-arm64/README.md) · [Registry and Kubernetes](deploy/stage6/README.md) · [KEDA and Grafana](deploy/stage7/README.md)
