# Stage 7 worker autoscaling benchmark

Under a single matched 208-second trace, KEDA and the Kubernetes HPA scaled the sentiment Deployment from **one to four warm workers** and returned to one **71 seconds into the lull**. The autoscaled arm used **45.5% fewer ready-replica seconds** than the fixed four-replica arm. Both arms missed the frozen 99% valid and 250 ms p95 targets at the 24 requests/sec peak.

![Offered and timely predictions, desired and ready workers, and p95 latency across the matched trace](timeline.png)

## One-worker calibration

Eight steady trials ran in two rate orders over 4, 8, 12 and 16 requests/sec, each for 15 measured seconds on a warm worker. The highest rate that passed the frozen gate in both repetitions was **8 requests/sec**. The policy uses **6 valid requests/sec per replica**, or 75% of that observed rate. The second HPA signal averages queued and in-flight items over 10 seconds, with a target of 1.5 items per worker. The two metrics can independently recommend more warm capacity.

| Offered requests/sec | Valid responses across repeats | Client p95 range | Frozen gate passes |
| ---: | ---: | ---: | ---: |
| 4 | 100% | 94–97 ms | 2/2 |
| 8 | 100% | 79–96 ms | 2/2 |
| 12 | 96.67–100% | 75–190 ms | 1/2 |
| 16 | 87.50–98.75% | 107–193 ms | 0/2 |

[Calibration trial records](calibration.json)

## Same offered traffic, different capacity

| Metric | Fixed four | HPA one to four |
| --- | ---: | ---: |
| Issued requests | 1,997 | 1,997 |
| Valid predictions | 1,150 | 1,325 |
| Timely predictions | 610 | 943 |
| Full-trace client p95 / p99 | 586 / 1,002 ms | 415 / 472 ms |
| Timely predictions/sec at 24 offered | 3.42 | 8.49 |
| Peak client p95 | 656 ms | 420 ms |
| Desired-replica seconds | 832.00 | 513.84 |
| Ready-replica seconds | 828.56 | 451.37 |
| Approximate worker CPU-seconds | 473.45 | 329.69 |
| Peak combined worker RSS | 1,636 MiB | 1,596 MiB |

HPA first requested more capacity **13.4 seconds** into sustained demand. The first new worker was ready at **24.4 seconds**, about 11 seconds after the first higher desired count. The fourth ready worker appeared during the peak. Neither arm sustained the target for two consecutive eight-second windows during that peak.

The two-second burst produced 28 overload responses with the warm floor of one. The already warm fixed pool served all 56 requests in that burst. The dynamic run stayed at its floor through the short burst and the 5–7 requests/sec threshold steps. The later sustained phase drove the scale-up. The fixed run recorded 35 client transport timeouts in its peak, all preserved in the results. Both runs matched gateway validated demand to all issued k6 requests and recorded zero generator drops and golden-label mismatches.

The arms ran sequentially on the same one-node ARM64 kind cluster with two gateways, the same sentiment bundle and four-item batching settings, and 2 vCPU and 1,536 MiB limits per serving worker. The fixed arm ran first. These are measured lab outcomes from one paired trace. Replica-seconds and CPU-seconds approximate capacity exposure, and the fixed local node count stayed constant. Client p95 includes quick overload replies and client transport errors, so read it with the valid and timely counts.

The original collector sampled scheduled status for completed pods as well as live ones. The corrected Prometheus range replay selects only Running or Pending pods for that scheduled-count series. Desired and ready counts in the table come directly from Deployment metrics.

[Matched workload phases](trace.json) · [Deployment and Grafana runbook](../../deploy/stage7/README.md)


## Recovery drills and dashboard

- Removing one gateway from Prometheus made both scaling queries empty. Removing the second preserved that state. KEDA reported fallback and warmed two replicas in **39.5 seconds**. Both gateways returned HTTP 200 predictions during complete scrape loss. Restoring both scrapes brought the deployment back to one ready replica.
- Cordon kept **three requested pods unschedulable** while the HPA wanted four and one remained ready. The 40-second test offered 961 requests and served 427 valid predictions, with 506 HTTP 429s, eight HTTP 503s and 20 HTTP 504s. After uncordon, the first recovered sample showed three warm workers.
- The dashboard was served by the lab's Grafana instance with **eight provisioned panels**, and a real Prometheus proxy request succeeded.

The measured pair used the original 256 MiB artifact-init memory limit. A Linux cold-worker bootstrap later exited with code 137. The final image uses a 640 MiB limit for the init container's staging and verification of the 268 MB tar. Serving-worker limits stayed at 2 vCPU and 1,536 MiB. The supplemental fault drills used the final version.

[Comparison audit](comparison.json) · [Fault results](faults.json) · [Dashboard verification](dashboard-verification.json) · [Provenance](provenance.json) · [Raw archive](raw-evidence.tar.gz) · [Archive checksum](raw-evidence.tar.gz.sha256)

The checksum-verified ARM64 image export and original observations are retained on SSK under `.relay/`. Extract the raw archive and run `python3 scripts/audit_stage7.py <archive>/comparison <output.json>` to reproduce the comparison from client events and sampled capacity.
