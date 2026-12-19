# Stage 4 — Deadline-aware batching

The Stage 4 Compose overlay enables batch scheduling in the Go gateway. The existing Compose file retains Stage 3's direct, unbatched route. Both use one worker, the same model, and the same CPU and memory limits.

```sh
python3 -m worker.bundle --dest .relay/models/sentiment-v1
docker compose -f compose.yaml -f compose.stage4.yaml up -d --build --wait
python3 scripts/stage3_smoke.py http://127.0.0.1:8080
python3 scripts/stage4_smoke.py http://127.0.0.1:8080 http://127.0.0.1:9090/metrics
```

The worker can execute up to 32 items in one RPC. The scheduler permits one active batch and bounds queued work by item count, input bytes, compatible key, and queue age. The registered key pins model, version, schema, and padded tensor width. Empty queues are removed. Eligible keys take turns when the worker becomes free.

## Timing and outcomes

A compatible batch becomes eligible when it fills, when its oldest live item reaches the formation timer, or when a caller approaches its deadline. Formation time stops at eligibility. Time spent waiting for the worker is tracked separately.

Before dispatch, the scheduler uses a 60 ms per-item service estimate and a soft 250 ms target to choose a FIFO prefix that fits the earliest budget. It still permits a singleton when the estimate is pessimistic. Client deadlines remain hard limits. A request that waits more than 180 ms without dispatch receives `429`. An expired client budget receives `504`.

Canceled callers leave the pending queue promptly or stop waiting for the shared result. The worker reply is matched by request ID, so malformed or reordered replies cannot cross callers. For dispatched work, the gateway RPC uses the latest remaining item deadline capped at the RPC limit. ONNX execution may continue after the RPC ends. The worker keeps its execution slot until the underlying computation returns.

## Compare the defaults

`RELAY_BATCH_SIZE=1` runs the same scheduler with one item per RPC. A size of `0` selects direct dispatch. Set `RELAY_BATCH_FORMATION` to change the formation window. The opt-in overlay defaults to a four-item cap and 8 ms formation window. Four matches the largest prefix the default 250 ms target and 60 ms/item estimate can admit. Set the cap to sixteen to reproduce the primary measured candidate. The benchmark scripts freeze the soft target and service estimate across every profile.

See the [measured comparison](../benchmarks/stage4-arm64/README.md) and the [benchmark guide](../benchmarks/README.md) for the frozen controls, raw runs, and threshold definitions.
