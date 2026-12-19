# Stage 05 — Route across replicas and recover from worker loss

[Previous — Dynamic batching](04-dynamic-batching.md) · [Next — Registry and Kubernetes](06-model-registry-and-kubernetes.md)

**Outcome.** Relay routes each batch to a warm worker serving the selected version, degrades predictably under overload, and measures the impact of slow, draining or abruptly failed workers. Start with directly addressed Docker Compose replicas. Stage 6 replaces the endpoint source while retaining the routing behavior.

## Define worker state and eligibility

Each routing entry includes a stable worker identity for its process lifetime, address, model and version, readiness state, capacity in slots and items, and recent transport health. Advertise a worker only after the Stage 2 warmup passes. A worker can be `warming`, `ready`, `draining`, or temporarily quarantined. Ready workers must still have capacity for the batch. When discovery drops an endpoint or it starts draining, stop assigning new batches while allowing existing work to finish when possible.

Use a reusable gRPC connection per live endpoint. Close connections when an endpoint is removed and outstanding calls complete or the drain grace expires. If restarting at the same address, the new worker identity has fresh capacity and health state. Add a bounded rescan or refresh path so removed entries cannot accumulate and a temporarily stale endpoint does not stay eligible indefinitely.

## Implement and compare two policies

1. **Round robin.** Rotate through currently eligible workers. Skip full or unready workers. Keep the selection state local to the scheduler and handle changes to the worker pool without losing accounting for active calls.
2. **Least outstanding work.** Use each worker's uncompleted dispatched items plus any work reserved locally for it. Begin with item count for fixed shapes. If mixed shapes dominate service time, measure whether an estimated token-weighted cost improves results before adopting it. Break ties with round robin to avoid a persistent hotspot.
3. **Reserve and release.** Selection and reservation must be consistent inside the gateway. Every finished, failed or expired RPC releases its reservation once. Each worker also enforces its own concurrency cap across gateways, since gateway-local counters cannot reserve global capacity. With more than one gateway, report policy scores as local estimates and record worker pushback.
4. **Handle unavailable capacity.** When every compatible worker is busy, keep waiting only inside the Stage 4 queue and deadline bounds. No ready replicas for a known model returns service unavailable. Admission exhausted because the queue is full returns overload. Waiting to the request deadline returns a timeout. Export these outcomes separately.

## Contain errors and retries

Retry only explicitly eligible stateless inference failures, such as a transport failure, if enough of the original deadline remains. Start with at most one extra attempt per user request and a bounded shared retry budget. Keep retries pinned to the original version and use another eligible worker when available. Keep the original public request ID and a separate attempt number for correlation. A failed RPC can have already consumed worker compute, so retries do not guarantee exactly-once execution. The client receives at most one terminal result.

Treat invalid input, contract mismatch, client cancellation and exhausted deadlines as terminal. Surface worker admission failures as pressure so the scheduler can redirect within budget instead of retrying indefinitely. Confine quarantine to repeated eligible failures, make the threshold and cooldown configurable, and use a limited re-entry probe. A transient failure from one worker must not quarantine the entire version.

For graceful drain, stop new assignments, allow already admitted calls inside a measured grace, and clean up the worker process when the interval ends. For abrupt loss, account for in-flight requests immediately when the transport reports failure or the deadline elapses. Track client recovery separately from replica replacement, since the first useful recovery might come from an existing warm worker.

## Run controlled fault drills

Use the same model, resource allocation, workload and batching configuration in both policies.

| Drill | How to exercise it in the project lab | Evidence to keep |
| --- | --- | --- |
| Balanced control | Replay a stable workload against equivalent workers. | Per-worker item counts, p95/p99 and successful predictions. |
| Uneven service time | Use a test-only latency injection on one worker and replay mixed-length inputs. | Routing decisions, queue age, tail latency and per-worker concurrency. |
| Graceful drain | Start a cooperative termination while known requests are active. | No new dispatches after the drain is observed, plus completed and expired calls. |
| Abrupt worker loss | Stop one test worker without its graceful shutdown path while generating load. | Detected time, reroute time, recovery time, failed requests and additional attempts. |
| Saturation and recovery | Exceed capacity briefly, then return to the steady rate. | Bounded memory and queues, explicit rejections, and the time back to the steady objective. |
| No eligible worker | Take all replicas for one version out of readiness. | Prompt 503s for that version. Any unrelated model already running continues independently. |

Timestamp the trigger, the last dispatch to the failed worker, the first sustained recovered interval, and the time any replacement becomes warm. Count retries per issued request and report the client-visible loss even when the worker pool recovers quickly. Define recovery as a return to the objective for a fixed window chosen before the drill.

## Implementation and results

The [replica guide](../../routing/README.md) covers the Compose topology, policy flags, metrics and reproduction commands. The [benchmark matrix](../../benchmarks/stage5-arm64/README.md) reports two repetitions at 8 and 36 offered requests/sec for each policy and worker condition. The [incident timelines](../../benchmarks/stage5-arm64/recovery.md) record graceful drain, abrupt loss, saturation and complete worker unavailability.

The two-replica lab met the low-load gate in seven of eight trials. Both policies missed the gate at 36 requests/sec. The single-replica loss drills completed every client request, with two additional worker-attempt items after the abrupt kill. The complete outage produced 31 HTTP 503s. Stage 6 will replace the static Compose addresses with a versioned discovery source.

## Verified before advancing

- [x] A batch is routed only to workers serving its selected model version and shape.
- [x] Recovery preserves deadlines and produces one terminal outcome per client request. No retries occur after the budget is exhausted.
- [x] The slow-worker test explains when least outstanding work helps and how much policy change it adds at uniform load.
- [x] Draining, abrupt failure and overload each produce distinct metrics and a reproducible incident timeline.

**Keep.** Routing policy configuration, fault drill scripts for your own test cluster, recorded recovery timelines, and a short account of the best configuration. Stages 1–5 form a usable mid-project demo before the full control plane exists.

**Further reading.** [gRPC health checking](https://grpc.io/docs/guides/health-checking/) · [Kubernetes pod termination lifecycle](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/#pod-termination)
