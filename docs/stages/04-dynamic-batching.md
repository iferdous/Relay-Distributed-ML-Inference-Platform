# Stage 04 — Add deadline-aware dynamic batching

[Previous — Go gateway and baseline](03-go-gateway-and-baseline.md) · [Next — Load balancing and recovery](05-load-balancing-and-recovery.md)

**Outcome.** The Go scheduler can combine concurrent, compatible requests and return the correct result to each caller. It bounds work at every queue and protects short waits under low traffic. Compare batching against Stage 3 using one worker, one gateway, and the same model and CPU quota.

## Agree on compatibility and resource limits

Use a batch key composed of model, resolved version, schema or adapter revision, and compatible input shape or length bucket. The first runtime uses a fixed padded sequence shape per version. That allows serving text inputs of varying natural length through one bucket. If later adding variable padding or length buckets, define them before enqueueing and validate the chosen shape at the worker. Mixed model IDs or versions never share a batch.

Every item carries its original request ID, immutable version, enqueue time, deadline and completion handle. Bound queued request count and approximate bytes per queue, queue count, global queued work, and in-flight work. Model keys come from known registry state and bounded input buckets. Remove empty inactive queues so old versions cannot accumulate state. If a limit is reached, complete admission promptly with the Stage 1 overload result.

## Place the scheduling decisions in one owner

Use one clear owner for queue mutation and timer scheduling. A Go event loop per scheduling shard can accept enqueue, cancel, worker-available, timer, and completion events through bounded channels. Pick the simplest layout that satisfies throughput at this stage, and avoid holding a queue lock while performing a worker RPC.

1. **Admit and enqueue.** Reject a canceled call or a request with too little time for meaningful execution. Add valid items to a compatible queue and identify the oldest live item. A timer is derived from that item's enqueue time and the formation budget. New arrivals must not extend its waiting period.
2. **Form a batch.** Flush when the configured item count is reached or the oldest live item's timer fires. Treat the formation timer and total queue wait as different metrics. Once a batch is eligible, a busy worker can still delay dispatch. Count waiting items against admission limits continuously and expire requests when their deadlines cannot be met.
3. **Reserve capacity and dispatch.** Scheduler arbitration should let a quiet model run alongside a hot model. A round of eligible queues with per-model caps is a reasonable first policy. Before dispatch, remove expired items, reserve a real in-flight slot, and set a bounded batch RPC deadline.
4. **Handle independent deadlines.** A caller's deadline controls that caller's result. Use a batch deadline bounded by the dispatch time plus the configured RPC cap and the latest live item deadline. A short-deadline item can time out while others still receive valid outputs. If all callers cancel and cancellation is supported, cancel the shared RPC. Release the worker slot only when the RPC or underlying accounted work has actually finished.
5. **Demultiplex results.** Map results by request ID and complete an item at most once. Late responses after expiration are discarded for that caller. Missing or duplicate IDs, wrong version and malformed results are protocol failures. A typed per-item error affects its item. Batch completion releases the reservation and wakes scheduling.

When batch size is one, go through the same scheduler and instrumentation for the controlled comparison. Keep the original Stage 3 one-worker baseline as a check on the cost of introducing the scheduler.

## Make time and queue behavior testable

| Case | Expected evidence |
| --- | --- |
| A compatible burst fills the batch cap | Immediate dispatch with the configured count, subject to worker capacity. |
| One item at quiet load | Timer flushes a partial batch within the formation budget when a worker is idle. |
| Influx continues below the cap | The first live item's deadline drives the timer and does not move with each arrival. |
| Different versions or shapes arrive together | Batches maintain their keys and every response reports the right version. |
| One caller cancels before or during dispatch | Its item leaves the queue or finishes as canceled. Other items still finish correctly. |
| Worker remains busy past the formation timer | Queue age stays visible. Expired items time out and excess work is rejected. |
| Hot and sparse queues share capacity | Sparse requests receive dispatch opportunities and their tail latency remains observable. |
| RPC result races with cancel or timeout | Exactly one terminal state per item. No leaked goroutine or unreleased worker slot. |

Use a controllable clock and a fake worker to test deterministic timing, a synchronized integration test for result mapping, and `go test -race ./...` for enqueue/cancel/finish contention. Assert queue depth and in-flight work return to zero at the end of the test. Compare size-one results with batched results using the Stage 2 tolerance and identical preprocessing. [Go race detector](https://go.dev/doc/articles/race_detector)

## Measure the tradeoff

At matched offered rates, compare size 1 and representative caps of 4, 8, 16 and 32 where supported. Start with a small grid of formation delays relative to the latency budget. Keep concurrency, runtime threads, replica count, vocabulary and input sequence constant. Plot achieved batch sizes, formation wait, wait for worker capacity, execution time, goodput, p95/p99 and overload rate. Include a sparse-load run because the formation window may raise latency there. [Triton dynamic batching and queue policy](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/batcher.html)

## Verify before advancing

- [ ] Unit and integration tests cover both flush triggers, cancellation, output equivalence, fairness, queue limits, and shutdown.
- [ ] A high-load run preserves whole-system memory limits and returns explicit overload outcomes.
- [ ] At least one comparison documents the consequence of batching at quiet rates and at a rate near saturation.
- [ ] The default settings have a stated reason based on evidence. If batching helps only part of the workload, document that operating range.

**Keep.** Scheduler invariants and tests, batch configuration presets, raw comparison runs, and one batch tradeoff plot. Stage 5 adds worker selection without changing the public contract.
