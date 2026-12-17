# Relay benchmark

This benchmark becomes a performance baseline once the Go and Python prediction path exists. The Stage 1 profile, thresholds and fixture corpus define the pilot. Freeze them after the Stage 3 pilot before comparing optimizations.

```sh
# Inspect the workload without a live server.
k6 inspect benchmarks/k6/sentiment.js

# Spot-check a running local Relay endpoint.
RELAY_PROFILE=smoke RELAY_EXPECTED_VERSION=v1 k6 run benchmarks/k6/sentiment.js

# Run one sustained rate against the same endpoint.
RELAY_STEADY_RPS=10 k6 run --out json=benchmarks/runs/baseline-10.json   benchmarks/k6/sentiment.js
```

Create `benchmarks/runs/` before exporting raw results. Set `RELAY_PROFILE=trace` for the quiet, ramp, steady, burst, saturation probe and recovery phases in [workload.json](workload.json). A trace enforces zero dropped iterations and keeps failures visible for phase-by-phase analysis. Use separate steady runs to determine sustained SLO capacity. The initial gate is p95 round-trip latency of 250 ms and a 99% valid-response rate. The server deadline is 400 ms. The k6 transport timeout is longer so it can observe returned deadline errors.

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
