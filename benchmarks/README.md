# Relay benchmark

The Stage 3 control uses one Go gateway, one Python worker, a single worker slot, batch size one, and zero application retries. The frozen acceptance rule is at least 99% valid responses with client p95 at or below 250 ms, no dropped k6 iterations, and no observed golden-label mismatch. The gateway's server deadline is 400 ms.

The [published ARM64 baseline](stage3-arm64/README.md) includes the raw trial archive, checksums, and the additional 4 RPS refinement.

## Reproduce the full baseline

Start the Compose stack and install k6 2.4.0. Run from the repository root:

```sh
python3 scripts/run_stage3_baseline.py
```

The runner executes two 60-second steady trials at 2, 6, 8, 15, and 30 requests per second. It traverses the rates in ascending then descending order. A separate three-second smoke warmup precedes each measured interval. The final 156-second trace includes a ramp, burst, saturation probe, and recovery. A golden fixture replaces one in every twelve requests and alternates between the pinned positive and negative labels.

Raw k6 samples, gateway and worker Prometheus snapshots, per-trial logs, and the environment manifest are stored under `.relay/stage3-baseline/<run-id>/`. To regenerate the publishable CSV, JSON, and raw hashes:

```sh
python3 scripts/audit_stage3_baseline.py .relay/stage3-baseline/<run-id> benchmarks/stage3-arm64
```

If using non-default ports, set `RELAY_HTTP_PORT`, `RELAY_GATEWAY_METRICS_PORT`, and `RELAY_WORKER_METRICS_PORT` for Compose. Set `RELAY_BASE_URL`, `RELAY_GATEWAY_METRICS`, and `RELAY_WORKER_METRICS` to the corresponding URLs for the benchmark runner. The checked-in topology publishes only to loopback.


## Reproduce the Stage 4 batching comparison

The [published comparison](stage4-arm64/README.md) includes all trial data, a chart, and the native worker equivalence probe.

Start from the frozen Stage 3 model, workload, and resource limits. The overlay enables one batching worker slot and publishes only on loopback.

```sh
docker compose -f compose.yaml -f compose.stage4.yaml up -d --build --wait
python3 scripts/run_stage4_benchmark.py screen --id my-screen
```

The screen uses open arrivals at 15 and 30 requests per second for ten seconds each. It includes direct dispatch, the same scheduler at batch size one, caps of 4, 8, 16 and 32 at 8 ms, and a cap of 4 at 20 ms. Read the selected profile from the screen's `summary.json`. The primary comparison runs that profile and the same-image size-one control twice at 2, 8, 15, and 30 requests per second for 30 seconds each. It retains the Stage 3 success and latency targets.

```sh
python3 scripts/run_stage4_benchmark.py formal --candidate sixteen --id my-formal
python3 scripts/audit_stage4_benchmark.py .relay/stage4-benchmark/my-screen \
  .relay/stage4-benchmark/my-formal benchmarks/stage4-arm64
MPLCONFIGDIR=.relay/cache/matplotlib python3 scripts/plot_stage4_benchmark.py \
  benchmarks/stage3-arm64/summary.json benchmarks/stage4-arm64 benchmarks/stage4-arm64/comparison.png
```

The published screen selected `sixteen`. Use the profile selected by your own screen for a new comparison. The runner starts only the gateway when switching profiles, keeping the model worker, CPU allotment, and caller workload fixed. The frozen Stage 3 results remain available as the historical direct-dispatch control. Formation and worker-slot waits come from separate gateway histograms, and the reported p95 bounds for these metrics are histogram bucket bounds.

## Inspect or run one workload

```sh
# Inspect the workload without a live server.
k6 inspect benchmarks/k6/sentiment.js

# Spot-check a running local Relay endpoint.
RELAY_PROFILE=smoke RELAY_EXPECTED_VERSION=v1 k6 run benchmarks/k6/sentiment.js

# Run one sustained rate against the same endpoint.
RELAY_STEADY_RPS=10 k6 run --out json=benchmarks/runs/baseline-10.json   benchmarks/k6/sentiment.js
```

Create `benchmarks/runs/` before exporting raw results. Set `RELAY_PROFILE=trace` for the quiet, ramp, steady, burst, saturation probe and recovery phases in [workload.json](workload.json). A trace enforces zero dropped iterations and keeps failures visible for phase-by-phase analysis. Use separate steady runs to determine sustained SLO capacity. The frozen gate is p95 round-trip latency of 250 ms and a 99% valid-response rate. The server deadline is 400 ms. The k6 transport timeout is longer so it can observe returned deadline errors.

`relay_issued` counts logical client calls. `relay_valid_prediction` checks response status and core fields. `relay_timely_predictions` counts valid responses within 250 ms. The client trend includes every issued outcome. An HTTP success enters the valid-response numerator only if its shape is consistent with the contract. The harness does not check statistical model accuracy. Report goodput as timely predictions divided by the measurement interval; retain generator drops, total valid outcomes and transport errors separately.

Record the Git revision, model and fixture digests, warmup, time window, per-worker resources, runtime threads, and generator resources with every run. The corpus selection is a fixed rotation using the manifest seed. Keep runs single-generator for paired comparisons. Run a separate warmup and wait for readiness before the measured interval. Report a generator-limited run as such.

| First comparison | Control | Change |
| --- | --- | --- |
| Batching | One gateway and worker, maximum batch size 1 | Batch size and formation limit |
| Routing | Equal worker pools with round robin | Least outstanding work |
| Scaling | Fixed peak-sized pool | Bounded HPA under the same trace |
| Worker failure | Equivalent no-fault interval | Graceful drain or abrupt loss |
| Model rollout | Stable deployment | Candidate promotion or injected regression |
| Drift | Stable synthetic input stream | Longer inputs or an undersampled window |

See the [final benchmark stage](../docs/stages/10-benchmarks-cost-and-showcase.md) for availability and cost accounting.

## Stage 5 replica routing

The [routing guide](../routing/README.md) gives the Compose, k6 and failure drill commands. Keep the host and container limits fixed across both routing policies. The two-replica results and the earlier single-worker results are separate measurements.

## Stage 6 Kubernetes verification

The [kind evidence](stage6-kind/README.md) records the real dual-model deployment, EndpointSlice rollout, persistence, and outage drills.

## Stage 7 worker autoscaling

The [fixed/dynamic comparison](stage7/README.md) includes per-worker calibration, an identical open-arrival trace, desired and ready capacity, and deadline/overload outcomes.
