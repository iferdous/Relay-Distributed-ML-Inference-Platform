# Architecture

Relay has two paths with different availability requirements. Inference needs a fresh route, a compatible warm worker and time remaining. Changing a release also needs PostgreSQL, the artifact service and the Kubernetes API. Keeping the database off the request path lets known workers serve through a registry outage. See the [topology diagram](../README.md#system-architecture).

## A request through the data plane

```mermaid
sequenceDiagram
 participant C as HTTP client
 participant G as Go gateway
 participant S as Scheduler
 participant P as Replica pool
 participant W as Python worker
 C->>G: POST text, optional shorter timeout
 G->>G: Validate bytes and input, pin release key
 G->>S: Submit item and caller context
 S->>P: Compatible FIFO prefix
 P->>W: PredictBatch over reserved channel
 W->>W: Validate, tokenize, ONNX, decode
 W-->>G: Key and identified per-item results
 G-->>C: Selected release and prediction or typed error
```

Go handles many waiting clients with contexts and shared long-lived gRPC channels. One scheduler coordinates admission and wakeups instead of starting a formation timer per item. Python keeps tokenizer, tensor assembly and postprocessing next to ONNX Runtime. Native CPU execution owns its threads and can continue after a client deadline. Relay validates correlation, sentiment confidence or vector shape and norm before handing results to callers. [Dispatch implementation](../gateway/dispatch.go) · [Worker transport](../worker/grpc_service.py)

## Dynamic batching

```mermaid
flowchart TD
 A[Ingress key and context] --> B{Queue item and byte budgets?}
 B -->|full| X[429]
 B -->|space| Q[FIFO per compatible key]
 Q --> T[Prune canceled, expired and over-wait items]
 T --> D{Full, timer or deadline trigger?}
 D -->|wait| Q
 D -->|eligible| S[Wait for scheduler slot]
 S --> F[Select budget-fitting FIFO prefix]
 F --> P[Reserve RPC and advance key cursor]
```

The key includes model, release, schema revision and input width. For each additional item the scheduler compares predicted completion with the earliest effective deadline minus reserve and the soft latency target. It allows the first viable item through even if the estimate is pessimistic. Formation time ends when eligible. Capacity wait continues until dispatch. That distinction explains the 10 ms formation and 200 ms capacity-wait p95 bucket bounds in the 30 RPS batched run. [Selection](../batcher/selection.go) · [Queue and cancellation](../batcher/scheduler.go)

## Loss of a worker

```mermaid
flowchart LR
 A[Reserved RPC] --> B{Unavailable?}
 B -->|yes| C{Eligible alternate, credit and time?}
 C -->|yes| D[One retry with same key and item IDs]
 C -->|no| E[Return terminal outcome]
 B -->|no| F[Validate reply or map failure]
 D --> E
 P[Readiness probes] --> Q[Quarantine or reopen process]
```

Least-outstanding minimizes reserved items among eligible workers with a rotating tie breaker. Reservations belong to a process identity so a late release cannot decrement its replacement. Each gateway sees only its own reservations. Worker admission is the final authority. A lost reply may cause duplicate computation. Budgeting retry work bounds amplification. Readiness, prompt overload and exactly one client result are distinct from guaranteed successful delivery. [Replica pool](../routing/pool.go) · [Recovery measurements](../benchmarks/stage5-arm64/recovery.md)

## Version deployment

```mermaid
sequenceDiagram
 participant O as relayctl
 participant A as S3 artifact store
 participant D as PostgreSQL
 participant R as Reconciler
 participant K as Kubernetes
 participant G as Gateways
 O->>A: Verify and register bundle by digest
 O->>D: Immutable version then deployment intent
 R->>D: Read current generation under model lock
 R->>K: Apply versioned Service and Deployment
 K->>A: Worker init fetches and verifies bytes
 R->>D: Record observed readiness and stable revision
 R->>K: Publish routing ConfigMap
 K-->>G: Route snapshot and ready EndpointSlices
 G->>G: Verify worker contract with Describe
```

Identical registration is replayable. A failed upload-to-database sequence can leave an unreferenced object. Deployments use generation checks to reject stale writes. First warm activation establishes the stable release, and later explicit activation retains the predecessor. During Kubernetes API loss gateways allow 20 seconds of cached discovery. PostgreSQL and artifact PVCs are single-instance lab services. [Registry](../registry/database.go) · [Reconciler](../registry/controller.go) · [Discovery](../cluster/discovery.go)

## Release traffic

Each per-model snapshot names a stable release, optional candidate, integer weight and revision. The gateway hashes its own request ID, pins the selected key and returns the revision. Applying a newer snapshot changes future assignments. Candidate eligibility expires six seconds after the route read. A promoted release becomes cached stable, so a disconnected gateway may require Service removal during a revert. [Decision policy and recovery](../deploy/stage8/README.md)

## Autoscaling and observation

Prometheus collects gateway queue depth, active items and validated pre-admission demand. KEDA exposes signals to Kubernetes HPA, which owns the annotated Deployment scale field. An incomplete gateway scrape removes the signals and can trigger fallback. Scaling adds warm capacity only after scheduling, artifact verification and model startup. A two-second burst exhausted the single-worker floor before additional replicas could help. [Signal definitions](../deploy/stage7/monitoring.yaml) · [Measured scaling trace](../benchmarks/stage7/README.md)

The local showcase console is an optional observer. It polls a bounded set of Prometheus series and reads the lab registry and events. The prediction playground uses the ordinary HTTP route. Stopping the console has no effect on serving or reconciliation.
