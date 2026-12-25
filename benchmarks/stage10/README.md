# Relay final benchmark and reliability study

The warm fixed pool passed the frozen client gate in **1/3** traces. Autoscaling passed **0/3**. Across all repeats, fixed served **3,751** timely predictions and HPA served **3,449**.

The HPA used **28.5% fewer desired replica-seconds** across the matched traces. The modeled cost of occupying one whole node was the same in each arm. The capacity policy changed how many timely predictions that node delivered. This is evidence from a one-host kind lab running synthetic sentiment requests.

[Final console walkthrough](console-walkthrough.gif) · [Reproduction runbook](../../deploy/stage10/README.md) · [Raw evidence](raw-evidence.tar.gz) · [Checksum](raw-evidence.tar.gz.sha256) · [Derived results](summary.json) · [Cost worksheet](cost.csv)

## Three alternating-order capacity pairs

![Paired timely throughput and client p95 by offered traffic phase](performance.png)

Each arm ran the same 154-second open-arrival schedule with two gateways and the same model, routing and scheduler settings. The fixed pool started with four warm workers. The autoscaled pool started at one and could grow to four. Pair 1 ran fixed first, pair 2 ran HPA first, and pair 3 ran fixed first. Each arm had a separate three-second, 1 RPS warm-up and at least 16 seconds of quiet before measurement.

| Full trace metric | Fixed four, median (range) | HPA one to four, median (range) |
|---|---:|---:|
| Valid predictions per second | 8.91 (7.68–9.64) | 8.15 (7.84–8.32) |
| Timely predictions per second | 8.36 (6.36–9.64) | 7.35 (7.05–8.00) |
| Valid responses (%) | 92.33 (79.66–100.00) | 84.57 (81.35–86.38) |
| Client p95 (ms) | 336 (153–434) | 346 (229–370) |
| Client p99 (ms) | 451 (185–534) | 430 (325–441) |
| Desired replica-seconds | 616.0 (616.0–616.0) | 440.1 (438.8–441.6) |
| Ready replica-seconds | 616.0 (616.0–616.0) | 419.7 (418.1–422.5) |
| Estimated worker CPU-seconds | 289.0 (224.7–312.7) | 238.7 (226.0–248.9) |
| Peak combined worker RSS (MiB) | 1610 (1597–1631) | 1578 (1576–1587) |

The fixed runs offered 4,456 requests, with 4,040 valid outcomes. The HPA runs offered 4,452 requests, with 3,744 valid outcomes. The raw events preserve exact issued counts, timeouts and rejections. All six had zero generator drops and zero observed golden-label mismatches. A local font-cache preparation overlapped part of the third fixed run’s lull, after its peak. The run was retained and the scope is still one shared host. The p95 and p99 include all client outcomes. A two-second burst has roughly 56 requests per repetition, so its tail is especially sensitive to a few outcomes. Recovery estimates and capacity integrals use time-stamped samples.

HPA first added a warm replica 5.4–7.4 seconds after the first higher desired count. A return to the warm floor was observed in 3/3 traces, 73.1–78.2 seconds into the lull.

| Traffic phase | Offered/s | Fixed median timely/s | HPA median timely/s | Fixed phase gates | HPA phase gates |
|---|---:|---:|---:|---:|---:|
| Quiet | 3 | 3.00 | 3.00 | 3/3 | 3/3 |
| Burst · 2 s | 28 | 28.00 | 14.50 | 2/3 | 0/3 |
| Gap | 3 | 3.00 | 2.90 | 2/3 | 0/3 |
| Peak · 50 s | 24 | 20.38 | 17.60 | 1/3 | 0/3 |
| Lull · 80 s | 2 | 2.00 | 1.95 | 3/3 | 0/3 |

The shorter burst is a different test from a sustained arrival rate. The sustained peak was the highest tested steady phase in this trace.

## Availability and recovery under fault

![Client errors, latency and ready replicas during worker kill and gateway replacement](recovery.png)

Each drill used a 50-second, 4 RPS trace through the Kubernetes Service proxy. Separately, a laptop-side client probed liveness and readiness approximately once per second through that same proxy. A valid prediction had the expected response shape, model and version. The harness checked known labels periodically. An issued request contributes a failure if it reaches an overload, timeout, transport failure, or another terminal error. A successful response is timely at or below 250 ms.

The recovery timer starts at the action or the control marker. It ends when the first two consecutive five-second buckets show at least 16 completions per bucket, at least 99% valid predictions and p95 at or below 250 ms. This clock includes confirmation time, even if no request failed. The first observed pod change is a separate detection measurement.

| Drill | Valid / issued | Timely | p95 (ms) | Health probes | Ready probes | Observed fault (s) | Recovery confirmed (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| No fault | 201/201 | 201 | 109 | 49/49 | 49/49 | — | 10.33 |
| Worker drain | 201/201 | 198 | 144 | 49/49 | 49/49 | 0.96 | 13.89 |
| Worker SIGKILL | 200/200 | 200 | 109 | 49/49 | 49/49 | 1.91 | 10.27 |
| Gateway replacement | 198/200 | 198 | 113 | 49/49 | 49/49 | 0.94 | 10.90 |

Across the four trials, the Service proxy returned 200 on **196/196 liveness and 196/196 readiness probes**. Prediction clients recorded **800/802 valid results**, including two HTTP 504s during gateway replacement. Three additional valid results exceeded 250 ms in the drain trial. The abrupt drill confirmed exit code 137 and a new inference container restart count. Reachability probes are sampled and share the API-proxy route. The measurements do not estimate continuous uptime, regional resilience, or loss of the entire kind node.

## Modeled cost

![Two independent cost bases per million timely predictions, over three pairs](cost.png)

| USD per million timely predictions | Fixed four, median (range) | HPA one to four, median (range) |
|---|---:|---:|
| Whole-node price basis | 7.29 (6.31–9.58) | 8.28 (7.61–8.64) |
| Worker allocation price basis | 10.50 (9.10–13.81) | 8.53 (7.82–8.93) |

- **Whole node.** The model normalizes a $160/month 8-vCPU Linux IPv6-only Lightsail plan to 730 hours, then charges the same 154 node-seconds per arm, **$0.00938** each. The example includes the plan's bundled disk. The cloud VM is a pricing reference. The measured performance came from the Apple M3 host. All control-plane, gateway, registry, object-store and telemetry work is co-resident on the measured node. The example assumes private lab traffic and no separate load balancer, managed control plane, or transfer overage. [AWS Lightsail bundle rates](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html)
- **Worker allocation.** Price each sampled desired replica-second at a reference Linux ARM rate for 2 vCPU and 4 GB in US East (N. Virginia). That is an illustrative task shape. Relay's worker memory limit in the test was 1.5 GiB. This view excludes gateway and shared platform capacity, separate storage, transfer, and provider billing minima. It shows how a change in requested worker time and timely output would combine under a linear allocation. [AWS Fargate pricing](https://aws.amazon.com/fargate/pricing/)

Each rate is applied to its matching resource seconds, then multiplied by 1,000,000 and divided by timely predictions. The two views are separate. They model allocation and output using local measurements and public list rates. No cloud resources were provisioned. Cost per million uses measured timely predictions over the matched window.

## Release and drift sequence

The first release observation held at zero canary exposure after the stable comparison exceeded the 250 ms guard. The rehearsal preserved that rejected evidence. The repeat included a healthy stable control and withdrew the candidate embedding Service endpoints. Both gateways confirmed rollback after **2.65 s** from the decision command. Sentiment drift fired after **44.02 s** in the following replay. The archived release and drift subdirectories contain the exact operation, response and observation logs. Those runs are independent of the capacity and availability estimates. [Canary method](../stage8/README.md) · [Drift method](../stage9/README.md)

## What the earlier controls established

| Controlled experiment | Finding |
|---|---|
| Direct baseline | At 4 RPS, both historical steady trials passed and the baseline was reproduced with real predictions. [Stage 3](../stage3-arm64/README.md) |
| Batching | The fixed-width CPU model's latency rose with batch size. At 15 RPS, batching returned fewer timely predictions than cap one. [Stage 4](../stage4-arm64/README.md) |
| Replica choice | Least outstanding work helped timely throughput in both slow-replica repeats at 36 offered RPS. Both policies missed the gates at that load. Four historical incident drill summaries were independently reproduced. [Stage 5](../stage5-arm64/README.md) |
| Restore and registry | A database outage blocked mutations while both models served through warm routes. The restore drill reported its separate deadline misses. [Stage 6](../stage6-kind/README.md) |
| Autoscaling sensitivity | The original single Stage 7 trace had a different peak and host context. Its dynamic arm had higher timely throughput than fixed four. Stage 10 repeats isolate the comparison only within the current paired trace. [Stage 7](../stage7/README.md) |

## Current-checkout baseline

The standalone Docker Compose path was built and exercised from the current clean checkout. This spot check confirms the reference topology still boots and answers queries using the same pinned sentiment model. The fresh 60-second, 4-RPS smoke served **240/240 valid predictions** with **77 ms p95** and zero generator drops. It passed the frozen gate. The separately archived Stage 3 sweep remains the saturation baseline. The fresh data is in `baseline/` inside the Stage 10 evidence archive.

## Machine, workload and replay

Apple M3, eight host logical CPUs and 16 GiB physical memory. Docker Desktop 29.5.2 used a Linux ARM64 VM with eight CPUs and 7.75 GiB. The comparison ran on Kubernetes 1.35.8 and Python ONNX workers using the pinned FP32 DistilBERT bundle. Each sentiment worker had a 2-vCPU / 1.5-GiB limit, two execution slots and two ONNX threads. Batches held up to four items. The native k6 2.4.0 generator shared the host with the node. Separate direct gateway port-forwards drove the capacity trials. The Service proxy drove the reliability trials. The archive includes exact UTC times, tool versions, image IDs, replica provenance, model/tokenizer digests, per-arm telemetry and original client events.

```sh
(cd benchmarks/stage10 && shasum -a 256 -c raw-evidence.tar.gz.sha256)
mkdir -p .relay/stage10/replay
tar -xzf benchmarks/stage10/raw-evidence.tar.gz -C .relay/stage10/replay
python3 scripts/audit_stage10.py .relay/stage10/replay .relay/stage10/replayed
```

[Experiment definition](experiment.json) · [Public price snapshot](pricing.json) · [Figure source](plot.py)
