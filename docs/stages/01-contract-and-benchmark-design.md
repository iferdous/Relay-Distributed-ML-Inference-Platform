# Stage 01 — Define the serving contract and benchmark

[Next — Containerized ONNX worker](02-containerized-onnx-worker.md) · [Final benchmark and showcase](10-benchmarks-cost-and-showcase.md)

**Outcome.** A developer can describe exactly what Relay will serve, and a reviewer can decide whether a future build improved the service. This stage defines the contract and test inputs. Performance targets and results remain provisional until you run the baseline pilot in Stage 3.

## Start with one operating scenario

A product-feedback service sends text to Relay for sentiment tagging. The same public endpoint must handle quiet traffic, a sustained spike, a worker failure, and a candidate model release. A shift toward longer feedback should produce a separate drift signal. Follow this scenario through all ten stages so every infrastructure feature has an observable effect on an integration.

Working assumptions for this walkthrough:

- Use Go for the gateway, scheduler, and deployment control, Python and ONNX Runtime for model execution, Docker for packaging, and Kubernetes for orchestration.
- Use a CPU-first local lab. Start with a licensed DistilBERT-family sentiment artifact and validate the exact ONNX export and tokenizer available for your architecture. Add a small embedding model in Stage 6 to prove a second model contract. A cloud run is optional.
- Serve stateless prediction requests. Callers use one request per HTTP call. Multiple versions can run at once, and routing chooses one version before a request enters a batch.
- Start with a single operator and trusted model sources. GPU scheduling, general multi-tenancy, and an admin web app are later extensions. A CLI and an operations dashboard cover the demo.

## Map the serving path

```mermaid
flowchart LR
    Client["Feedback service"] --> Gateway["Go gateway"]
    Gateway --> Queue["Versioned batch queue"]
    Queue --> Worker["Python worker and ONNX Runtime"]
    Operator["Operator CLI"] --> Control["Go deployment controller"]
    Control --> Registry["PostgreSQL registry"]
    Control --> K8s["Kubernetes worker deployments"]
    Control -->|Route revision| Gateway
    K8s -->|Ready endpoints| Gateway
    Store["Digest-pinned artifact store"] --> Worker
    Gateway --> Metrics["Prometheus and Grafana"]
    Metrics -->|Valid demand rate| Scale["KEDA and HPA"]
    Scale -->|Replica count| K8s
    Gateway -->|Approved feature summaries| Drift["Asynchronous drift job"]
```

Follow a request through the gateway, versioned queue and ready worker. The control plane publishes routing revisions and reconciles deployments. HPA adjusts replicas. Drift uses sampled summaries from completed requests, so a slow analysis job can lose samples while prediction remains available.

## Specify the interfaces

`POST /v1/models/{model}/predict` accepts the input defined by that model's schema. A sentiment request might be:

```json
{"text":"The replacement arrived quickly and works well."}
```

An illustrative response:

```json
{
  "request_id": "req-example",
  "model": "sentiment",
  "version": "v1",
  "prediction": {"label": "positive", "confidence": 0.97}
}
```

The score above illustrates the shape. Use the pinned artifact to generate actual fixtures. Keep the response envelope stable while letting `prediction` vary according to the model's declared output schema. Version aliases are internal routing state. Return the concrete serving version to the client and record it on the dashboard.

| Case | HTTP outcome | What the client or operator learns |
| --- | --- | --- |
| Valid inference completed within the request deadline | 200 | A response passed the version's output contract. |
| Malformed JSON or schema violation | 400 | The caller can correct the request. |
| Request body exceeds the configured byte limit | 413 | The caller needs to send a smaller payload. |
| Model name is unknown | 404 | The endpoint has no matching registered model. |
| Admission queue or per-caller quota is full | 429 | The request was refused before dispatch. |
| Known model has zero ready workers or an eligible worker failure exhausts recovery | 503 | Serving capacity is temporarily unavailable. |
| Relay's request deadline expires | 504 | The prediction could not complete within the allowed time. |
| Unexpected internal failure | 500 | The request ID lets the operator locate the event. |

Use a consistent error body with `request_id`, `code`, and a safe message. Client disconnects may end the request before a response can be sent. Record them as a distinct outcome in telemetry. Any explicit requested deadline can shorten the platform deadline, subject to validation and a server cap.

The future CLI should register a pinned artifact and schema, inspect deployment and replica readiness, change traffic through a rollout operation, roll back, and retire an inactive version. Treat management operations and prediction access as separate permissions.

## Define correctness, latency, and load

1. **Create two fixture sets.** A small golden fixture set covers expected labels and output shape, UTF-8 input, empty and oversized text, truncation boundaries, and batch equivalence. A larger replay corpus spans short, medium, and long inputs in known proportions. Record its source, license, hash, and selection seed. Keep raw production text out of the lab.
2. **Choose an input policy.** Set byte and item limits before parsing, a tokenizer maximum length, and an explicit truncation policy. For v1, deterministic truncation with a recorded flag supports the drift experiment. Treat a field that violates the public schema as invalid even if the runtime could accept it.
3. **Write the measurement definitions.** Goodput is timely, valid predictions divided by measurement seconds. Sustained SLO capacity is the highest offered rate tested that meets the run's latency and success targets without sustained load-generator drops. Record p50/p95/p99 and the success rate separately, so a service cannot hide overload behind low latency on the few requests it accepts.
4. **Draft targets.** Pick a request deadline, p95 budget below that deadline, and valid-request success threshold. Record the rationale, the duration of each phase, the required number of trials, and your CPU/RAM cap. Review these once after the Stage 3 pilot and freeze them before comparing batching or autoscaling.
5. **Use independent arrival rates.** Give k6 a scheduled rate even when responses slow. Include quiet, steady, ramp, sustained burst, recovery, and mixed-length traffic. Keep input order and seed for paired runs. Record scheduled demand, issued requests, dropped iterations, verified responses, and status classes. [k6 open and closed load models](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/open-vs-closed/) · [k6 dropped iterations](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/dropped-iterations/)

## Set up the project

The following are implementation artifact paths to create as the project progresses:

```text
relay/
  api/             HTTP contract and schemas
  proto/           Go/Python gRPC contract
  gateway/         admission, routing and scheduling
  worker/          model adapters and ONNX inference
  controller/      registry reconciliation and rollout policy
  deploy/          Docker Compose, Kubernetes and monitoring
  benchmarks/      k6 scenarios, run manifests and raw-data schema
  fixtures/        golden requests and replay corpus metadata
  docs/           architecture decisions, incident and rollout runbooks
```

Record machine architecture, available cores and memory, Docker runtime, and how the load generator will be isolated. Start CI with formatting, contract and fixture validation, then add the integration tests from subsequent stages. Pin dependencies as each component arrives. The first useful run should require one documented setup path.

## Verify before advancing

- [ ] A developer can explain what a valid prediction request and response look like, including the serving version and error shape.
- [ ] The fixture manifest contains licensed data and a verified model source. Golden and replay inputs have stable identifiers or hashes.
- [ ] The scenario matrix names the baseline, each controlled change, the offered load, the success criteria, and the raw evidence to keep.
- [ ] Local lab assumptions and the optional cloud evidence are written down. A different machine or corpus gets a new benchmark identity.

**Keep.** API contract, fixture manifest, proposed SLOs, and benchmark matrix. Stage 2 implements the smallest path capable of proving prediction correctness.

**Further reading.** [Google SRE on service-level indicators](https://sre.google/workbook/implementing-slos/) · [ONNX Runtime documentation](https://onnxruntime.ai/docs/)
