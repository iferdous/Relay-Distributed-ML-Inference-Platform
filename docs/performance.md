# Reading the measurements

The [Stage 10 report](../benchmarks/stage10/README.md) adds three alternating capacity pairs, a reliability matrix and a public-rate cost worksheet. This guide preserves the earlier controlled studies and their original run scope.

![Throughput, p95, goodput, batch caps, failover timing and latency percentiles](../benchmarks/showcase/results.png)

The first row shows the mean of two trials per point with the observed range shaded. Direct dispatch used 60-second trials, size one and sixteen used 30 seconds. The cap screen is one 10-second trial per setting. The abrupt-loss timeline measures from the kill, including replacement warmup. The last panel uses full-trace client percentiles.

![Matched fixed and dynamic replica capacity under traffic](../benchmarks/stage7/timeline.png)

The capacity timeline shows desired and ready workers alongside traffic. There is no controlled speedup experiment holding everything constant at each individual replica count. Reading its phases as a linear scaling curve would conflate cold start, changing load and shared CPU contention.

## Experimental conditions

Apple M3, eight logical CPUs, macOS host, Linux ARM64 Docker VM with 8 CPUs and 8,321,994,752 bytes, no GPU serving. Exact macOS release and physical RAM were not captured in every historical manifest. The generator shared the host. The common model is pinned FP32 DistilBERT SST-2 v1, fixed width 128, two ONNX threads. The primary load sweep uses k6 open arrivals with a default 25 preallocated and 120 maximum VUs. VUs supply arrivals, so realized concurrency varies with response time. Workload overrides and image hashes are recorded with the experiments.

| Experiment | Workers and measurement | Evidence |
|---|---|---|
| Worker execution | Direct worker probe without the Go scheduler | [Profile](../benchmarks/stage2-local-arm64.json) |
| Direct baseline | One slot, cap 1, 2–30 RPS, 3 s warmup, two 60 s trials per rate | [Results and manifests](../benchmarks/stage3-arm64/README.md) |
| Batching | Same 2 vCPU / 1.5 GiB worker, one slot. Screen caps 1–32 and formation 8/20 ms. Formal 2/8/15/30 RPS, two reversed-order trials per configuration after warmup | [Screen](../benchmarks/stage4-arm64/screen/manifest.json) · [Formal](../benchmarks/stage4-arm64/formal/manifest.json) |
| Routing | Two workers, two slots each, four gateway slots, cap 4. Separate warmup, two 15 s trials per condition at 8/36 RPS, optional 100 ms delay on B | [Policy matrix](../benchmarks/stage5-arm64/README.md) · [Fault controls and timestamps](../benchmarks/stage5-arm64/recovery.md) |
| Kubernetes deployment | Two gateways, warm two-model lab, 120 HTTP probes through pod replacement, follow-up restore probes | [Lifecycle and independent follow-ups](../benchmarks/stage6-kind/README.md) |
| Autoscaling | Fixed four then HPA 1–4, warm workers, 2 vCPU/1536 MiB each, cap 4, one pair. Calibration used two 15 s trials at 4/8/12/16 RPS. Trace included 2–28 RPS phases | [Trace](../benchmarks/stage7/trace.json) · [Configuration](../benchmarks/stage7/provenance.json) · [Results](../benchmarks/stage7/README.md) |

At 36 RPS with the delayed replica, least outstanding delivered 6.07–6.33 timely/s and round robin 5.20–5.67. Uniform high-load trials changed order between repeats. During autoscaling the fixed pool handled the short burst cleanly, while the single-worker floor returned 28 overloads. At 24 offered/s the dynamic arm produced 8.49 timely/s versus 3.42 fixed, both below the gate. Single-host contention and fixed-first ordering limit causal interpretation. Ready-replica seconds measure capacity exposure. A fixed host accrued the same runtime in both arms.

## Reproduce

Use the stage reports for checksum lists, raw archives, image identities and exact run commands. The comparative figure and console read versioned CSVs and incident JSON directly. From the checkout with Python and Matplotlib installed:

```sh
python3 benchmarks/showcase/plot.py
python3 scripts/run_stage3_baseline.py --help
python3 scripts/run_stage4_benchmark.py --help
python3 scripts/run_stage5_benchmark.py --help
python3 scripts/run_stage7.py --help
```

The frozen gate requires 99% valid results, client p95 ≤250 ms, zero generator drops and zero golden-label mismatches. Per-request timely success and aggregate gate attainment answer different questions. For histograms, a reported bucket edge is an upper bound. Read all-outcome latency with the error mix.

[Fresh 4 RPS control, end-to-end checks and raw replay](showcase.md)
