# Stage 07 — Scale workers from measured demand

[Previous — Registry and Kubernetes](06-model-registry-and-kubernetes.md) · [Next — Canary rollouts and rollback](08-canary-rollouts-and-rollback.md)

**Outcome.** A sustained increase in valid demand adds warm workers. A lull eventually removes excess replicas within safe bounds. A burst shorter than model startup is handled by admission limits and the warm floor. Compare this policy against fixed replicas with the same offered workload and worker resources.

## Measure capacity before choosing a target

For each model version you will autoscale, run one warm worker at the chosen CPU and memory limits using the default Stage 4 batch policy. Sweep offered rates with the representative input mix. Identify the highest sustained rate that meets the frozen success and p95 targets without generator saturation. Repeat the measurement and choose a per-worker target below that rate to leave headroom. A material change to model, input length distribution, runtime threads, or batching settings can change the target.

Use the following policy as an estimate:

```text
target replicas ≈ ceil(valid pre-admission demand per second / target requests per second per worker)
```

For example, 110 requests per second at a target of 30 suggests four replicas before bounds and control-loop behavior. This illustrates the arithmetic. Actual HPA decisions also reflect configured tolerance, metric availability, evaluation timing, current state and scaling policies. HPA normally evaluates on a periodic loop with a 15-second default interval. Scrape, scheduling, download, and warmup add delay before a replica is useful. [Kubernetes HPA algorithm and behavior](https://kubernetes.io/docs/concepts/workloads/autoscaling/horizontal-pod-autoscale/)

## Use one controller for replica count

1. **Count valid demand before queue admission.** Increment a gateway counter for each validated public request after its concrete version is selected. Count the logical request once, including requests rejected by capacity. Exclude internal retries and health probes. Demand falls incorrectly if the metric records only admitted or completed work during overload.
2. **Aggregate across gateways.** Record a rate from per-instance counters and aggregate by the exact model and version. Use a Prometheus expression returning one finite scalar for the target. Distinguish a healthy workload with zero traffic from a missing or stale series. Test the handling of a counter reset, gateway replacement, and a real quiet period.
3. **Expose demand to HPA.** Use a KEDA Prometheus trigger targeting the model-version Deployment with a per-replica `AverageValue` threshold. Validate the generated HPA, the external metric it reads, its units and sample values. The Go reconciler manages the workload template and scaling policy configuration, and relinquishes continuous ownership of the Deployment replica field. HPA is the steady-state replica writer. Avoid a parallel CPU autoscaler or a reconciler loop that overwrites the replica count. [KEDA Prometheus scaler](https://keda.sh/docs/2.21/scalers/prometheus/)
4. **Set bounds and stabilize.** Keep a nonzero warm floor. Choose a maximum that fits the cluster and leaves room for required control and candidate workloads. Apply a scaling-up rate and a conservative downscale stabilization window appropriate to the measured startup time. Configure the intended metric failure behavior, for example a tested safe fallback within the allowed range, and alert when that behavior activates. Verify stabilization settings on the generated HPA. KEDA's cooldown setting governs its scale-to-zero behavior. HPA behavior settings govern downscaling between positive replica counts. [KEDA ScaledObject specification](https://keda.sh/docs/2.21/reference/scaledobject-spec/)
5. **Observe the stages of capacity.** Show desired, scheduled, pending, and warm-ready counts. Readiness depends on the model having loaded and warmed. Record enqueue age, admitted and rejected demand, time to ready, and worker utilization. A pending or restarting pod contributes zero immediate serving capacity.

Use queue age first as a diagnostic and an operator alert. Add it as a scaling signal only if experiments show demand rate alone fails under a changing mix and you can describe how the additional metric affects behavior. Keep the Stage 4 admission controls in place with any policy.

An illustrative single-version demand query is below. Choose the rate window after you measure scrape and warmup delays. Initialise counters for known active versions so normal zero traffic emits a real zero. Validate gateway scrape coverage and gate the result on acceptable coverage. If the result is empty, KEDA's `ignoreNullValues: "false"` makes the scaler report an error. Exercise the missing-series behavior with the chosen fallback and test partial scraper loss separately. [KEDA Prometheus trigger specification](https://keda.sh/docs/2.21/scalers/prometheus/#trigger-specification)

```promql
sum(rate(relay_valid_prediction_requests_total{model="sentiment",version="v1"}[2m]))
```

## Compare against fixed capacity

Run a fixed configuration sized for the sustained peak and a bounded dynamic configuration with the same resources per worker, model digest, runtime, warmup policy, workload trace, and success criteria. Preserve the load phases and time boundaries across runs.

| Scenario | What to check |
| --- | --- |
| Brief spike below startup time | The warm floor and queue bounds determine early latency and rejections. Record whether new replicas became ready after the spike ended. |
| Sustained spike | Desired replicas rise and warm capacity follows. Record detection to desired, desired to ready, and ready to SLO recovery. |
| Long lull | Downscale follows the configured stabilization behavior. Queue age remains stable and ready count stays above the floor. |
| Scrape interruption or stale input | The system distinguishes absent telemetry from no traffic, shows the fault, and uses the configured safe behavior. |
| Node cannot schedule a new worker | Pending count and scheduler events explain why desired capacity did not become usable. Overload remains explicit and bounded. |
| Step changes near threshold | Check for oscillation in replicas, sustained queue age, and inflated rejection or startup cost. |

Track ready and provisioned worker replica-hours, CPU-seconds, memory usage, p95/p99, success rate and goodput. Fewer worker replica-hours can free capacity on a fixed Kubernetes cluster while the nodes continue to incur charges. Stage 10 will report allocated or modeled cost separately from billed spend. [OpenCost specification](https://opencost.io/docs/specification/)

## Implementation and verification

The [autoscaling runbook](../../deploy/stage7/README.md) describes the live metrics and the handoff that makes HPA the only steady-state replica writer. The calibrated sentiment policy uses two external metrics: valid demand before admission and the mean of the combined queue and in-flight item counts. Queue age remains diagnostic. Prometheus calculates demand and pressure only when both gateway scrapes are fresh. KEDA supplies a two-replica fallback while telemetry is unavailable and holds any larger current count.

The [measured comparison](../../benchmarks/stage7/README.md) used a 6 requests/sec per-replica demand target based on a one-worker pass at 8 requests/sec in both repetitions. The dynamic arm reached four warm replicas under 24 offered requests/sec and returned to one during the 2 requests/sec lull. It used 45.5% fewer ready-replica seconds than the fixed arm. Both arms missed the peak service targets. The Grafana dashboard was loaded in the live lab and verified through its Prometheus data source.

## Verified before advancing

- [x] The rate feeding HPA measures valid pre-admission demand for exactly one model version and excludes internal retries.
- [x] The HPA target comes from a measured per-worker curve. Floors, ceilings and fallback work on the actual cluster.
- [x] A burst and lull show expected changes in warm capacity, latency, errors and resource use. Short spikes and stale telemetry are tested separately.
- [x] The Grafana view shows offered demand, successful throughput, tail latency, queue age, overload, and desired versus ready replicas on one timeline.

**Keep.** Capacity calibration runs, KEDA/HPA configuration, dashboard panels and paired fixed/dynamic raw output. Stage 8 uses warm capacity and per-version telemetry to protect releases.
