# Stage 06 — Deploy versioned models on Kubernetes

[Previous — Load balancing and recovery](05-load-balancing-and-recovery.md) · [Next — Worker autoscaling](07-worker-autoscaling.md)

**Outcome.** An operator registers and deploys a model through the CLI or management API. A Go reconciler creates the necessary Kubernetes resources and makes the version eligible for serving only when its workers are warm. Deploy sentiment plus a second model with a distinct contract, such as MiniLM embeddings.

## Separate metadata, artifacts, and running state

| Record | Essential fields and behavior |
| --- | --- |
| Model | Stable ID and public name, adapter family and lifecycle state. |
| Model version | Immutable version, digest and source, artifact locator, schema and preprocessing revisions, output metadata, resource profile and provenance. Enforce uniqueness of model plus version. |
| Deployment intent | Model-version reference, desired lifecycle, deployment generation, initial replica setting and operator identity. Store autoscaling policy separately from individual desired replica changes after Stage 7. |
| Observed deployment | Last processed generation, ready and pending counts, conditions, safe error details and timestamps. Values come from the cluster and runtime readiness. |
| Routing state | Stable version, revision and applicable traffic weights. Stage 8 extends the stable-only policy to canaries. |

Store these records in PostgreSQL using migrations. Store model bundles separately by content digest through an artifact interface. Use a filesystem adapter for unit tests and a maintained S3-compatible backend for the cluster lab. Verify the retrieved bytes before a worker serves them, even when the locator points to a known object. The original MinIO Community repository is archived. Verify the maintenance status, architecture support and upgrade path for the backend you select. [MinIO Community archive](https://github.com/minio/minio) · [MinIO support status](https://www.min.io/pricing)

## Give deployment changes a replayable control path

1. **Register.** Validate artifact metadata and runtime compatibility. Make a bundle available under its digest, then create the immutable metadata row. A repeated registration with identical content can return the existing version. Conflicting bytes for the same version fail. Handle partial uploads and orphaned artifacts with conservative cleanup rules. Never retire an artifact used by an active or retained rollback version.
2. **Record desired state.** A CLI command such as `relay deploy sentiment --version v1 --replicas 2` writes a versioned deployment intent and returns an operation ID. This illustrates the CLI to implement. A wait or status command reports conditions such as registered, warming, ready and failed.
3. **Reconcile.** Use a deterministic resource name and ownership metadata for one Kubernetes Deployment and scoped worker discovery service per model version. Read desired and observed state, apply the missing changes, and retry safely after transient failures. Use generation or revision checks to prevent an older operation from overwriting a newer one. Run one reconciler initially or elect one writer if replicating it.
4. **Discover ready workers.** Watch the version's EndpointSlices and resolve eligible pod addresses. Combine EndpointSlice conditions with the worker's actual model identity. A terminating or unready endpoint is excluded from new scheduling. Refresh watches after interruption and keep the last known stable routing snapshot with observable freshness. [Kubernetes EndpointSlices](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)
5. **Operate two planes.** Run two gateway replicas in the reliability topology. Each has bounded local queues and refreshes the same routing revision independently. Cache the last-known stable route to survive a short control-plane outage. Only existing, reachable warm workers can continue serving during that outage. Management mutations must fail clearly when durable state is unavailable.

## Deploy safely on a local cluster

Version the Compose and Kubernetes configuration alongside code. Pin images, separate namespace configuration, set resource requests and limits, and document the Kubernetes architecture. A startup probe covers model loading, readiness follows warmup and drain state, and liveness reflects whether the process can continue. Size the termination grace for the admitted deadlines and measured shutdown behavior. During shutdown, coordinate the worker and gateway so no new requests are accepted by a draining instance. [Kubernetes probes](https://kubernetes.io/docs/concepts/workloads/pods/probes/) · [Kubernetes pod lifecycle](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/)

Use separate service accounts for the gateway, controller and worker. Give the gateway read access to relevant endpoints and route snapshots, the controller mutation access only to the resources it owns, and the worker only the artifact read privileges it needs. Keep secrets out of checked-in manifests and logs. Use private worker networking, separate deployment and inference authorization, and TLS for externally reachable endpoints. Enforce trusted artifact sources and size, tensor, memory and CPU limits even after digest verification.

## Rehearse lifecycle failures

| Case | Evidence to capture |
| --- | --- |
| Fresh install | Bring up postgres, storage, gateway and controller on a clean kind cluster, then deploy both models through the same operator workflow. |
| Repeated deploy request | Same desired generation or an explicit harmless result. No duplicate Deployment or version row. |
| Controller restart during creation | Reconciliation completes from persisted intent and observes the ready replica count. |
| Invalid ONNX bundle | Deploy shows a useful failure state. The worker never joins a ready pool. |
| Registry temporarily unavailable | Existing gateways keep using cached stable routing while health and staleness are visible. New deploys report failure cleanly. |
| Safe retirement | A stable, canary or retained rollback version is protected. An idle retired version drains and its artifact remains until retention allows cleanup. |
| Restore rehearsal | Recover metadata into a disposable database, reconnect verified artifacts, and reconcile to the expected version state. |

## Implementation and verification

The [kind runbook](../../deploy/stage6/README.md) covers the actual relayctl commands, SeaweedFS storage, PostgreSQL migrations and Kubernetes identities. The [Stage 6 evidence](../../benchmarks/stage6-kind/README.md) records a clean kind install, the sentiment and 384-dimensional embedding contracts, idempotent replay, rejection of an invalid bundle, and a database restore that reconciled the two stable versions.

Two gateways discovered both replacement sentiment pods without a static address list. All 120 sampled rollout predictions succeeded. PostgreSQL unavailability blocked deployment changes while both gateways served both deployed models. Loss of discovery access kept the cached routes briefly, then both gateways stopped serving after about 20 seconds and recovered after access returned.

## Verified before advancing

- [x] The sentiment endpoint and a second model with a distinct output schema run concurrently from the same registry.
- [x] Fresh-cluster deployment, idempotent replay, a failed artifact, and controller recovery are documented and tested.
- [x] Readiness matches actual warm serving capacity. The serving API remains available for reachable, already deployed models during the bounded control-plane test.
- [x] The operator can inspect current routing, failed conditions, and replica state from the CLI and telemetry.

**Keep.** Migrations, artifact manifest format, deployment and restore runbook, kind configuration, and demonstration output for two model families. Stage 7 changes the scaling policy within this topology.
