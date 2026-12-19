# Stage 3 unbatched baseline

The highest tested rate that passed both 60-second trials was **4 requests per second**. The first sampled rate to miss the gate was 6 RPS, which passed one of two trials. The gate requires at least 99% valid predictions and client p95 at or below 250 ms, with zero generator drops and zero golden-label mismatches.

| Offered RPS | Valid responses | Client p95 (ms) | Timely predictions/s | HTTP 429 total | Passing trials |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 100.00% | 133–136 | 2.00–2.02 | 0 | 2/2 |
| 4 | 100.00% | 150–156 | 4.00–4.02 | 0 | 2/2 |
| 6 | 97.22–99.17% | 130–132 | 5.83–5.97 | 13 | 1/2 |
| 8 | 94.80–96.67% | 106–135 | 7.60–7.75 | 41 | 0/2 |
| 15 | 77.47–84.89% | 90–93 | 11.63–12.72 | 339 | 0/2 |
| 30 | 41.75–42.94% | 75 | 12.53–12.88 | 2076 | 0/2 |

At 30 RPS, the worker delivered 12.53–12.88 timely predictions per second. Gateway counters show that all valid demand in the steady trials reached the worker path, and excess requests returned 429. Fast rejections pull down the all-outcome p95 during saturation. Interpret that percentile together with valid-response rate and goodput.

The 156-second burst-and-recovery trace issued 3,469 requests. It returned 1,460 valid predictions and 2,009 overload responses, with 9.35 timely predictions per second. The gateway’s own cap rejected 1 of those requests. The trace ends at 10 RPS, above this run’s passing range. The recovery phase measures the return from the spike to that offered rate.

## Method and evidence

The control used native Linux ARM64 Docker containers on an Apple M3, with one Go gateway and one Python ONNX worker. The gateway had a 0.5-vCPU limit. The worker had two vCPUs, 1.5 GiB memory, two ONNX intra-op threads, one execution slot, and batch size one. The native k6 generator ran outside Docker on the same physical machine. Each trial had a separate three-second warmup.

The main sweep tested 2, 6, 8, 15, and 30 RPS. A separate 4 RPS pair refined the gap after the first 6 RPS trial missed. Its image IDs, resource configuration, workload, and model digests matched the main run. Across all 13 trials, the generator dropped zero iterations and the 947 golden checks produced zero mismatched labels. Every issued request reconciled to a gateway terminal outcome.

- [Main sweep CSV](steady.csv) · [Main run manifest](manifest.json) · [Raw-data audit and trace phases](summary.json)
- [4 RPS refinement CSV](refinement/steady.csv) · [Refinement manifest](refinement/manifest.json) · [Refinement audit](refinement/summary.json)
- [Compressed raw k6 metrics and Prometheus snapshots](raw-evidence.tar.gz) · [Primary raw checksums](raw-sha256.txt) · [Refinement raw checksums](refinement/raw-sha256.txt)

Extract the archive into a local directory and rerun the audit on its `full` and `refinement` directories. Pass `--steady-only` for the refinement. The original run directories and both saved Docker images are retained in `.relay/` on SSK.
