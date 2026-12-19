# Stage 5 replica routing benchmark

Both policies served every request at **8 requests/sec with uniform replicas**. At **36 requests/sec with one slower replica**, least outstanding work delivered **6.07–6.33 timely predictions/sec**, compared with **5.20–5.67** for round robin. Both policies missed the success and latency targets at 36 requests/sec. The slow-replica comparison favors least outstanding for timely goodput in these two runs, with no consistent advantage in total valid predictions or worker allocation.

## Repeated matched-load results

Ranges show both trials. Timely goodput counts valid predictions returned within 250 ms. Client p95 includes quick overload responses and therefore needs to be read with the valid rate.

| Replica condition | Offered requests/sec | Policy | Timely predictions/sec | Valid responses | Client p95 | Trials passing |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| Uniform | 8 | Round robin | 8.00–8.07 | 100% | 74–77 ms | 2/2 |
| Uniform | 8 | Least outstanding | 8.00–8.07 | 100% | 80–86 ms | 2/2 |
| Slow B | 8 | Round robin | 8.07 | 100% | 207–209 ms | 2/2 |
| Slow B | 8 | Least outstanding | 7.60–7.87 | 96.67–100% | 212–225 ms | 1/2 |
| Uniform | 36 | Round robin | 2.80–8.13 | 42.14–68.58% | 393–404 ms | 0/2 |
| Uniform | 36 | Least outstanding | 3.27–7.73 | 46.11–63.77% | 402–404 ms | 0/2 |
| Slow B | 36 | Round robin | 5.20–5.67 | 45.29–50.00% | 403 ms | 0/2 |
| Slow B | 36 | Least outstanding | 6.07–6.33 | 42.33–46.95% | 403–404 ms | 0/2 |

At 8 requests/sec, both policies assigned almost exactly half the items to each replica. At 36 with worker B slowed, worker A received 50.1–51.5% of initial items under least outstanding and 52.7–52.9% under round robin. Occupied slots already limit assignments to a slower worker under either policy. The result gives no evidence that shifting a larger share to worker A explains the goodput difference. Under uniform load at 36, the gain changed direction between repeats, and both policies' scheduler capacity-wait p95 reached the 100–150 ms histogram buckets. Round robin passed all four low-load trials.

The audit reconciled **5,290 issued requests** to terminal gateway counters. It recorded 1,518 HTTP 429s and 621 HTTP 504s across the matrix, zero retries in the policy trials, zero k6 drops, and zero mismatches on 450 golden checks. A worker can return admission pressure even after a gateway reservation expires because native inference may still hold the execution slot.

## Method and resource footprint

The 16 trials used the frozen synthetic input rotation and the same pinned model. Each measured interval ran for 15 seconds, after a separate warmup. The second repeat reversed configuration and rate order. Uniform workers shared the same runtime setup. In the slow condition, a lab wrapper inserted 100 ms of sleep inside worker B's execution slot. The trial gate retained 99% valid predictions, p95 at or below 250 ms, no k6 drops and no golden-label mismatches.

The gateway was limited to 0.5 vCPU and 128 MiB. Each replica had a 2 vCPU, 1,536 MiB limit, two ONNX threads, and two execution slots. The topology therefore had aggregate limits of 4.5 vCPU and 3,200 MiB across three containers. The gateway used four dispatch slots and a four-item batch cap for both policies. The ARM64 Docker VM shared the host with the generator. Stages 3 and 4 used a one-worker topology, with their results recorded separately.

[Per-trial results](trials.csv) · [Inputs and image metadata](manifest.json) · [Raw trial hashes](raw-sha256.txt)


## Evidence and replay

[Failure recovery results](recovery.md) · [Raw k6, Prometheus, and gateway evidence](raw-evidence.tar.gz) · [Archive checksum](raw-evidence.tar.gz.sha256)

Extract the archive and run `python3 scripts/audit_stage5_benchmark.py <extracted>/matrix <audit-output> --drills <extracted>/drills` from the checkout. The audit reproduces the policy CSV and the four structured incident summaries. The original trials and checksummed image export are retained under `.relay/` on SSK.
