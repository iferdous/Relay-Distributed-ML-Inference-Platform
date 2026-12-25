# Stage 10 — Publish throughput, uptime, and cost evidence

[Previous — Drift monitoring](09-model-drift-monitoring.md) · [Start — Serving contract and benchmark](01-contract-and-benchmark-design.md)

**Outcome.** A reviewer can reproduce Relay's core experiments, assess what changed for users, and see which parts of the workload benefit. The portfolio claims come from saved runs. Publish the failures and limits alongside the improvements.

## Freeze a benchmark manifest for each run

Record the project commit, image digests, CPU and architecture, Docker/Kubernetes versions, node count and topology, allocatable resources and cgroup limits, model and tokenizer digests, model precision, runtime threads, worker and gateway counts, scheduler and scaling settings, workload and seed, generator placement, k6 version, request deadline, SLO thresholds, warmup, exact measurement interval and injected incident times. In cloud runs, also record region, instance classes, scaling bounds and billing source.

Hold these inputs constant within a paired experiment apart from the named change. Repeat each primary pair at least three times, alternate test order when practical, and publish median and range plus raw output. Capture cold startup separately. Keep enough traffic for terminal percentile estimates and disclose when a workload cannot support an interpretable p99. Mark generator-limited runs using scheduled, issued and dropped-iteration counts rather than treating generator failure as Relay downtime or Relay throughput. [k6 open-arrival models](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/open-vs-closed/) · [k6 dropped iterations](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/dropped-iterations/)

## Run the reproducible comparison matrix

| Experiment | Comparison | Evidence that should survive review |
| --- | --- | --- |
| Reference | Stage 3 single-worker and unbatched route, steady sweep through saturation. | Request success, p95/p99, max observed sustained passing rate and first miss. |
| Batching | Same path, size 1 versus selected size and formation delay settings. Keep workers fixed. | Goodput curve, achieved batch sizes, queue wait, p95/p99 and quiet-load penalty. |
| Routing | Round robin versus least outstanding work with a controlled slow worker. | Identical deployment budget, per-worker load, tail latency, and rejection counts. |
| Autoscaling | Fixed peak-sized pool versus dynamic pool on the same burst-and-lull trace. | Demand, warm capacity, SLO attainment, provisioned replica-hours and cost basis. |
| Recovery | No-fault control, voluntary drain, abrupt worker loss, and gateway restart. | Per-incident lost requests, retry attempts, trigger and recovery timestamps, and observed availability. |
| Releases | Healthy candidate promotion, candidate fault and rollback, and insufficient signals. | Traffic split, exposure, availability, detection time and rollback convergence. |
| Drift | Stable, deliberately shifted and undersampled replay. | Triggered feature, sample and coverage stats, alert delay and false alerts on normal fixtures. |

Keep one integrated scenario as the live demo. Run steady feedback traffic, introduce a sustained spike, demonstrate growth in warm capacity, and kill one worker in the test cluster. Roll out a faulty candidate after the system returns to steady state, then switch to the longer-feedback replay. Keep individual experiments as the basis for causal claims. Stage events that overlap can explain the demo, while isolated runs show which change drove an outcome.

For each trial, save the following files beside the manifest. Keep discoverable filenames even if you use different formats in the implementation.

| Artifact | Minimum fields |
| --- | --- |
| Request outcomes | Timestamp or time bucket, offered and issued counts, status class, response checks, latency, and serving or assigned version where available. |
| System samples | Ready and desired workers, CPU, memory, queue depth and age, batch size, and attempts by model version. |
| Incident log | Event, target and test-only trigger timestamp, first detection, remediation action, and first sustained recovery. |
| Cost worksheet | Measurement interval, unit and amount by resource, basis of each rate, shared allocation rule, and timely prediction count. |
| Experiment notes | Variant and control identifiers, deviations, discarded trials with reasons, and the resulting claim or open issue. |

## Calculate the headline metrics

**Throughput and tail latency.** Goodput is valid predictions delivered within the per-request latency budget divided by measurement seconds. Show total successful completions per second, issued load, all HTTP outcomes, timeouts and generator drops beside it. Define whether percentile plots represent successful response samples or all measured outcomes. If success-only, show success rate and deadline misses alongside the latency curve. Report the largest offered load tested that met both the frozen latency and success criteria for the full interval.

**Observed uptime and recovery.** Publish the valid-request success fraction over a named window and a separate external probe for continuous reachability. For the request-based fraction, the denominator includes issued valid requests ending in overload, temporary unavailability, errors or deadlines. Count correctness with the known schema and fixture assertions in the harness. Report time from each failure trigger to recovery, defined as the first return to the target sustained for the predetermined window. Show request losses and when p95 returned to target. A lab result informs incidents and windows you actually observed. [Google SRE on service-level indicators](https://sre.google/workbook/implementing-slos/)

**Cost.** For each fixed/dynamic pair, use the same interval, including idle capacity and warm time. Count worker CPU-seconds, memory, provisioned worker replica-hours and billed node-hours where applicable. Price nodes, storage, network, ingress/load balancing, control-plane fees, telemetry, and other material shared costs using explicit inclusion and allocation rules. Report whether the number is modeled, allocated or billed.

```text
cost per million timely predictions =
  cost for the measured interval × 1,000,000 / valid predictions within budget
```

If the denominator is zero, report that the cost per million is undefined and show total spend. A local pricing model uses dated rates for a specified region and hardware class. A billed-cost claim needs a bill or provider usage export, matched tags and time windows, and a note on credits or discounts. Worker scale-down on a fixed node pool may lower allocated usage while total node cost stays flat. [OpenCost specification](https://opencost.io/docs/specification/)

## Decide what the optional cloud run adds

Use independent cloud machines or explicitly label the measured failure domain. Local kind nodes are containers and share the laptop. A cloud validation can test loss of one independent worker node, while a separate load generator keeps the incident observable. If also testing node cost reduction, compare billable resources across both configurations and allow time for their actual removal. Set the spending cap and resource teardown before running, and record both usage and cleanup in the experiment log. [kind cluster configuration](https://kind.sigs.k8s.io/docs/user/configuration/)

## Deliver the showcase

- **README and architecture.** Explain who deploys a model, trace the public request through version selection and batching, show where replica and rollout decisions live, and describe the two lab topologies.
- **Reproduction path.** Provide one documented entry point for a clean local run and individual commands for load, faults, canary and drift. Include checks for network ports, fixture hashes and cluster readiness. Save benchmark definitions and raw files under versioned run IDs.
- **Three main visuals.** Plot offered load against goodput with p95 nearby. Plot errors, ready replicas and active version over an incident timeline. Compare per-million cost using a labeled cost basis and window. State hardware and workload alongside each visual.
- **Evidence report.** List which comparisons improved, tied or regressed across repeated runs. Explain a finding with a metric from the request path, such as time spent forming batches at low load or warmup dominating spike recovery.
- **Demo and runbook.** Show the CLI deploying a model and switching version traffic, the live dashboard during the load and failure sequence, and the exact artifact or event record that supports each claim. Include recovery and teardown steps.

Optional external reference: compare NVIDIA Triton only if you can match preprocessing, model digest, ingress scope, resources and CPU architecture. Keep the same-system control as the primary evidence for Relay's policies. [Triton dynamic batching](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/batcher.html)

## Implemented and verified

Three alternating-order capacity pairs used the same pinned workload in the ARM64 kind lab. The report shows valid and timely client outcomes, tail latency, HPA warmup, and both a fixed-node price basis and a worker allocation estimate. Autoscaling used 28.5% fewer desired replica-seconds. The median whole-node cost per million timely predictions rose from $7.29 to $8.28. The independent worker allocation estimate fell from $10.50 to $8.53.

The reliability suite recorded 800 valid predictions from 802 issued requests. Both sampled probe series succeeded across all four windows. Gateway replacement accounted for the two deadline errors. The separate showcase sequence reproduced canary rollback and drift, with the inconclusive initial release observation retained. The fresh Compose spot check verified the current direct serving path.

[Final benchmark, charts and raw archive](../../benchmarks/stage10/README.md) · [Operator runbook](../../deploy/stage10/README.md)

## Verified before publishing

- [x] A clean checkout reproduces a valid prediction, second-model deployment, and the primary baseline.
- [x] Repeated controlled experiments report valid request counts, exact measurement windows, observed variation, and comparable configurations.
- [x] Every uptime, throughput and cost claim identifies its test scope and links to raw evidence.
- [x] A reader can audit what received traffic during a rollback and see why the drift alert fired.
- [x] The README, report, charts and demo agree. Placeholder measurements have been replaced with actual observed values before publishing.

**Keep.** Run manifests, raw metrics, derived data, chart sources, report, reproducible scripts, architecture diagram and demonstration recording. These artifacts substantiate the portfolio claim.
