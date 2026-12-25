# Relay portfolio brief

**Short description.** Relay serves versioned ONNX models behind a Go gateway that budgets request time across queueing, batching, replica selection and execution.

**Technical description.** Relay separates concurrent request scheduling from CPU model execution and release management. Python workers run pinned sentiment and embedding adapters. A Go controller reconciles immutable PostgreSQL release records and S3 bundles into Kubernetes Deployments. EndpointSlices and worker handshakes determine eligibility. Prometheus, KEDA and HPA scale the sentiment deployment from validated demand and queued/in-flight items.

## Three engineering achievements

1. Implemented a byte- and item-bounded, deadline-aware batching scheduler with compatible FIFO queues, cancellation pruning and per-item correlation. Compared it against both direct dispatch and a size-one scheduler. At 15 RPS batching reduced timely goodput on the tested CPU workload.
2. Designed process-scoped reservations, two replica policies and an alternate-worker retry budget. The abrupt-loss drill recorded two retried items and 121/121 successful responses, including 87 within 250 ms. [Measured incident](../benchmarks/stage5-arm64/recovery.md)
3. Integrated immutable release metadata, observed generations and live discovery with single-owner replica scaling. The matched HPA trace used 451.37 ready-replica seconds versus 828.56 fixed, with 943 versus 610 timely responses. [Measured comparison](../benchmarks/stage7/README.md)

## Resume bullets

- Built a Go/gRPC inference gateway with deadline-aware batching, process-scoped replica reservations and budgeted failover. A controlled worker kill under load returned 121/121 successful predictions with two retried items.
- Engineered versioned ONNX deployment and load-driven Kubernetes autoscaling across PostgreSQL, S3, EndpointSlices and KEDA, reducing ready-replica time by 45.5% in a matched 208-second local workload.

## 30-second recruiter pitch

Relay answers a practical serving question. When traffic arrives faster than a CPU model can run, which requests can still finish on time? I built the scheduling, replica routing and release reconciliation, then measured client outcomes under load and worker loss. One result changed my expectations. Larger batches often hurt this model, while keeping a warm alternate let the gateway survive a worker kill. The repo includes the raw trials and an interactive console for inspecting those tradeoffs.

## Two-minute technical explanation

Start at ingress. Two requests for sentiment can share execution only when their model, release, schema and tensor width agree. The gateway resolves that identity once and bounds the queue by both count and bytes. A timer, full batch or expiring budget can make work eligible. When capacity opens, the scheduler estimates the largest FIFO prefix that can still finish on time.

Next consider two gateways and two workers. Each gateway has an independent view of outstanding work. A local reservation avoids an extra coordination hop but cannot guarantee the worker will admit the call. The worker enforces its own slots. A retriable transport failure can go to a different compatible process once if enough time and retry credit remain. Inference is side-effect-free here, but a lost reply can still duplicate computation.

Finally, separating control from serving lets cached routes survive a database outage. A controller turns a registered version and deployment intent into running workers. Gateways verify Kubernetes endpoint conditions and the gRPC contract. When the HPA owns scale, reconciliation preserves its decision. The single-host experiment shows that saving warm capacity and meeting a peak latency objective are different outcomes. The console lets a reviewer compare trial repetitions and see the failures directly.

## Interview questions

| Question | Answer |
|---|---|
| Why distinguish queue wait from execution time? | The gateway can spend a caller's budget before ONNX starts. Formation and capacity wait require different tuning. |
| Why can p95 improve under overload? | Fast 429s enter the all-outcome distribution. Compare valid and timely rates with latency. |
| Why pin a version before scheduling? | An activation during queueing or retry must preserve the selected schema, release and artifact semantics. |
| Why use a budget as well as a retry limit? | One retry per request can still double load across a fleet. Shared credits bound aggregate retries. |
| What happens if the registry fails? | Existing fresh routes keep serving. Management writes stop. Kubernetes discovery loss has a separate 20-second cache expiry. |
| Where did the savings come from? | Workers returned to a warm floor during the lull. The experiment measured replica time on a fixed node, so it cannot establish a cloud bill reduction. |

## Limits and next work

The deployment has a single local failure domain. Weighted canaries and revision-checked rollback are implemented. Drift alarms remain planned. Repeat the scaling pair in reversed order on isolated machines, add independent external availability probes, then attach a defensible node cost basis. [Architecture and tradeoffs](architecture.md) · [Stage roadmap](stages/)

For the GitHub About field use “Distributed ML inference platform featuring deadline-aware batching, replica-aware routing, fault recovery, and Kubernetes-native model deployment.” Suggested topics are `machine-learning`, `distributed-systems`, `mlops`, `inference`, `golang`, `python`, `kubernetes`, `onnx`, `grpc`, `model-serving` and `performance-engineering`. The short display name is Relay. The repository slug and release history remain available at their established locations.


## Final benchmark evidence

The final three-pair study found that autoscaling used **28.5% fewer desired replica-seconds** and lowered the modeled worker allocation cost per million timely requests from **$10.50 to $8.53**. Pricing a whole node for the same interval gave the opposite result, from **$7.29 to $8.28** per million, because the fixed pool delivered more timely predictions on aggregate. Those are public-rate estimates based on measured local workload outcomes. [Final report](../benchmarks/stage10/README.md)
