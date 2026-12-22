# Stage 08 — Canary, promote, and roll back model versions

[Previous — Worker autoscaling](07-worker-autoscaling.md) · [Next — Drift monitoring](09-model-drift-monitoring.md)

**Outcome.** Relay introduces a compatible model version to a small percentage of traffic, promotes it when it meets release criteria, and restores stable routing when a candidate regresses. The public endpoint stays the same. Record exposure, user-visible failures and time to recover.

## Define rollout state and concurrency

Use a durable rollout record with model, stable version, candidate version, desired traffic weight, revision, policy, operation ID, observed counts, decision history and timestamps. Begin with one active rollout per model. A single Go control owner may update that model's rollout with a revision check. Make CLI operations safe to replay after a network interruption or controller restart.

| State | Operator-visible condition | Behavior |
| --- | --- | --- |
| Preparing | Candidate exists at zero live weight and is warming. | Check schema compatibility, golden predictions and candidate capacity before routing. |
| Observing | Candidate weight is positive and the policy window is open. | Collect actual assigned and served versions, sample counts, latency, and failures. |
| Promoted | Candidate becomes stable after passing gates. | Preserve the former stable pool for a defined rollback window. |
| Held | Telemetry, sample volume, or usable capacity is insufficient. | Store the reason and block promotion until resolved. |
| Rolled back | Stable routing has been published and candidate admission is disabled. | Confirm the revision at gateways, drain candidate work, and record the outcome. |

## Prepare, route, and observe

1. **Verify compatibility.** Deploy the candidate in its own worker Deployment with no live weight. Compare model inputs and outputs against the stable endpoint. An incompatible change needs its own endpoint or an explicit contract migration. Run golden tests, verify readiness, and smoke-test the candidate without mixing this traffic into the canary statistics.
2. **Reserve capacity.** Keep a warm stable pool large enough to handle the expected traffic after rollback. Avoid scaling the stable pool down to a level that can serve only its canary-period share. Keep candidate start time, worker resource caps and placement visible. HPA remains the replica writer, so use the configured floor or policy for capacity.
3. **Publish a revisioned route snapshot.** Give both versions explicit integer weights that sum to a fixed total. Each gateway validates and atomically installs a full snapshot and ignores older revisions. Choose the version by hashing a server-generated request ID into a traffic bucket. The observable split converges with sample size. Pin the version before enqueue, preserve it through internal retries, and report it on every successful response.
4. **Require fresh canary routing.** A gateway that loses contact with the routing source stops admitting new candidate traffic after a finite freshness interval. It can still use the cached stable route if its workers are reachable. Export route revision and age per gateway, alert on stale state, and measure rollout and rollback propagation across both gateway replicas.
5. **Gate promotion.** Specify minimum samples for both versions, minimum observation duration, a success/error limit, and a latency limit. Compare absolute service targets and candidate-versus-stable changes over the same traffic window. If the window lacks samples, hold or cancel after the maximum observation duration. For a severe and reproducible candidate failure, define a fast rollback rule with explicit evidence. Keep normal canary tolerances separate from the emergency rule.

Record `assigned_version` on eligible demand even when an error prevents inference, and record `served_version` where the worker confirms execution. That lets you distinguish faulty candidates from platform-wide failures. Keep request IDs out of metric labels and capture them in sampled correlation logs. [Google SRE guidance on canaries](https://sre.google/workbook/canarying-releases/)

## Roll back traffic first

On a candidate-specific regression or an operator rollback, durably publish a new revision that sends new requests to stable. Ensure ready gateways observe the new revision or let old candidate eligibility expire within the documented limit. Drain already dispatched candidate work within its deadline. For queued candidate work, define a policy up front. A defensible default is to complete affected queued requests as unavailable with a distinct rollback reason. A client's next request will be eligible for the current stable route.

Record admitted candidate requests that finish after rollback begins and distinguish them from newly admitted traffic. Keep the rollout history, the affected version's conditions, and a sample of safe failure records. Keep both versions available through the retention window where capacity allows. If a rollback remains pending at some gateway, report partial propagation to the operator.

Reverting a previously promoted version has a different failure case. An isolated gateway may still treat the promoted version as its cached stable version. Give the rollback runbook a way to remove that stale gateway from traffic until it acknowledges the new revision, and test that the remaining gateways have capacity. Treat rollback as complete only after all serving gateways have applied the rollback revision or been removed from traffic.

## Verify with an operator walkthrough

| Scenario | Evidence to collect |
| --- | --- |
| Healthy candidate | Observed split over a large enough sample, passing thresholds, promotion decision, and new stable version. |
| Deterministic candidate slowdown or failure | Requests assigned to candidate, failures by version, time to detect, time to publish rollback, and time to last gateway acknowledgment. |
| Sparse traffic or missing telemetry | Rollout holds, decision includes the reason, and promotion does not proceed automatically. |
| Both pools regress | Healthy comparison scope is lost. Platform health triggers a separate alert or hold and the event records both outcomes. |
| Gateway loses route updates | After the freshness interval, no new candidate traffic is admitted there. The stable path and stale-state signal are visible. |
| Revert after promotion while a gateway is isolated | The stale gateway is removed from serving traffic until it acknowledges the rollback. Probe the remaining path and report any reduced capacity. |
| Rollout controller restarts | The existing revision and decision history reconcile correctly. No duplicate promotion or older snapshot overwrites it. |

## Implementation and verification

The registry persists a single rollout per model with revision checks, replayable operation IDs, and the observed policy decision. The gateways assign 0–99.99% candidate traffic in basis points using their own request IDs. Assigned version and revision are visible even on downstream errors. Both variants remain pinned through batching and retries.

The paired ARM64 lab promoted a 25% embedding canary after **55/55 candidate and 170/170 stable** predictions matched the golden response. The two gateways reverted a full promotion in **3.04 s and 3.20 s**. When the candidate lost its endpoints, the decision gate rolled back in **2.68 s and 3.59 s** from invocation. The corresponding interval from fault initiation to both confirmations was **8.07 s**. Linux CI ran its own candidate-failure drill.

Sparse evidence and an unhealthy control held promotion. The isolation drill confirmed fail-closed candidate admission after the short route lease. After promotion, the lab excluded a stale gateway from the Service and required a direct v1 response under the rollback revision before readmitting it. The measured timings use predictions directed to each gateway.

[Operator runbook](../../deploy/stage8/README.md) · [Measurements and raw traces](../../benchmarks/stage8/README.md)

## Verified before advancing

- [x] Version selection, response metadata, batch compatibility, retries and version-specific metrics agree.
- [x] A healthy candidate promotes and a faulty candidate rolls back under controlled load. Stable capacity can absorb the restored traffic.
- [x] Sparse or missing signals prevent promotion, and stale gateways have a tested candidate-admission limit.
- [x] An operator can recover using the CLI and relate every transition to a metric, threshold, sample count and timestamp.

**Keep.** Versioned rollout state, policy and benchmark trace, demonstration outputs, and a recovery runbook with manual controls. Stage 9 adds a data quality signal for already serving model versions.

**Further reading.** [Kubernetes canary deployment pattern](https://kubernetes.io/docs/tutorials/stateless-application/canary-deployment/) · [Google SRE on service-level indicators](https://sre.google/workbook/implementing-slos/)
