# Stage 5 replica recovery drills

The gateway kept serving through a graceful drain and an abrupt worker kill. Stopping both replicas made the prediction endpoint return HTTP 503 promptly, while gateway liveness stayed healthy. These are controlled lab observations on the same measured worker and gateway images.

| Drill | Client outcomes | Routing evidence | Recovery window confirmed |
| --- | --- | --- | --- |
| Graceful drain with active inference | 121 of 121 HTTP 200 | Drain detected 169 ms after trigger. The first successful survivor dispatch was assigned 20 ms after trigger. No new assignments reached the draining process after detection. | 3 seconds after trigger |
| SIGKILL with active inference | 121 of 121 HTTP 200 | Loss detected in 187 ms. The first successful survivor dispatch was assigned 21 ms after trigger. Two items retried and each went to the surviving worker. | 3 seconds after trigger |
| Burst from 6 to 100 requests/sec | 123 HTTP 200, 540 HTTP 429, 38 HTTP 504 during the burst | Queue peaked at 19 sampled items and 3,347 bytes. One 429 reached the initial recovery phase, followed by 53 valid responses. | 4 seconds after returning to 6 requests/sec |
| Both replicas unavailable | 90 HTTP 200 and 31 HTTP 503 across the trial | Three explicit checks returned 503 in 1.4–2.9 ms after readiness dropped. Liveness returned HTTP 200 in 2.2 ms. | 5 seconds after restarting both replicas |

The worker log recorded one active inference as it entered drain. The gateway recorded that call completing successfully about 21 ms later. The replacement warmed 1.21 seconds after the restart command for drain and 1.29 seconds after restart for abrupt loss. Those worker replacement times are distinct from the already-warm survivor's continued service. The killed worker's drill issued 123 worker-attempt items for 121 client requests, a 1.65% increase.

The burst lasted seven seconds and returned to a 6 requests/sec control. The largest recorded worker cgroup peak in that drill was 690 MiB against the 1,536 MiB limit. No container was OOM-killed. The route cap is 64 queued items globally and 32 per model key, with a global queue byte cap of 512 KiB and a per-key cap of 256 KiB. The JSON traces retain the sampled depth and the exact event timestamps.

## Drill controls

The single-worker loss tests held a worker slot with an extra 150 ms of lab delay and triggered while inference was active. The burst and total unavailability tests used identical workers. All drills used least outstanding and the same four-item batch cap. The steady drills sent 6 requests/sec for 20 seconds. The sampler uses client completion times for status counts and gateway reservation times for dispatch. A recovery window requires three consecutive one-second buckets, at least four timely predictions in each, at least 15 across the window, and no non-200 responses. Timely means a valid result within 250 ms. The recovery timestamp measures when that window had elapsed. The complete traces report aggregate latency separately.

Early saturation attempts exposed k6 worker allocation drops. The published trace preallocated 80 VUs for the burst and recorded zero dropped iterations. The uniform burst and total outage runs isolate their fault from the injected slowdown used to hold active work in the single-replica drills. All four published traces had zero generator drops and golden-label mismatches.

[Structured incident timelines](drills.json) · [Two-policy throughput report](README.md) · [Raw evidence](raw-evidence.tar.gz)
