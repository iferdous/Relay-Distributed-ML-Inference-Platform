# Stage 4 dynamic batching benchmark

The screen selected a **16-item cap and 8ms formation window**. At 30 offered requests/sec, the batched mode delivered **9.43–12.13 timely predictions/sec**. The same gateway scheduler with a size-one cap delivered **8.73–13.40**. The frozen Stage 3 direct-dispatch run delivered **12.53–12.88**.

The selected mode achieved 1 of 4 offered rates in both repeated trials under the frozen gate. The gate requires at least 99% valid predictions, client p95 at or below 250 ms, zero generator drops, and zero golden-label mismatches.

![Goodput, tail latency and valid responses across three controls](comparison.png)

## Repeated matched-rate results

| Offered requests/sec | Stage 3 timely/s | Size-one timely/s | Batched timely/s | Size-one p95 (ms) | Batched p95 (ms) | Batched valid | Batched mean size | Gates passed, size-one / batched |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 2.00–2.02 | 2.03 | 2.00–2.03 | 150–152 | 142–152 | 100.00% | 1.00 | 2/2 · 2/2 |
| 8 | 7.60–7.75 | 7.23–8.00 | 7.27–7.83 | 144–274 | 183–241 | 94.19–100.00% | 1.00–1.01 | 1/2 · 1/2 |
| 15 | 11.63–12.72 | 13.17–13.90 | 10.03–12.00 | 235–248 | 277–310 | 83.81–93.35% | 1.20–1.31 | 0/2 · 0/2 |
| 30 | 12.53–12.88 | 8.73–13.40 | 9.43–12.13 | 251–288 | 256–276 | 41.33–46.39% | 1.00–1.01 | 0/2 · 0/2 |

At 2 requests/sec, the selected mode formed batches averaging 1.00 items. At 30, the average was 1.00–1.01. The budget narrowed 1169 dispatches across the selected mode’s repeated trials. The 60 ms/item service estimate and soft 250 ms target permit up to four items when enough budget remains.

For the selected mode at 30 RPS, the gateway’s formation-wait p95 bucket bound was 10 ms and the worker-capacity-wait bound was 200 ms. The client p95 includes quick overload responses. Read it alongside valid response rate and goodput.

| Screening cap | Formation | Timely/s at 30 RPS | Client p95 (ms) | Mean executed batch |
| --- | ---: | ---: | ---: | ---: |
| Direct | 8ms | 13.70 | 65 | 1.00 |
| 1 | 8ms | 14.20 | 242 | 1.00 |
| 4 | 8ms | 14.70 | 241 | 1.01 |
| 8 | 8ms | 14.40 | 242 | 1.03 |
| 16 | 8ms | 14.90 | 243 | 1.01 |
| 32 | 8ms | 12.70 | 248 | 1.01 |
| 4 | 20ms | 13.00 | 252 | 1.01 |

At 15 offered requests/sec, the selected mode delivered 10.03–12.00 timely predictions/sec against 13.17–13.90 for the size-one scheduler. In the isolated worker probe, RPC time rose from 60 ms for one item to 226 ms for four and 459 ms for eight. This CPU workload offered little batching gain, and an eight-item call exceeded the 400 ms gateway budget even without queueing.

## Measurement and verification

The current-code control and candidate use the same Go and Python images, one inference slot, two worker threads, the same model and synthetic input rotation, and the same CPU and memory limits as Stage 3. The formal comparison used two 30-second trials per configuration and rate, with reversed ordering for the second pass. The historical Stage 3 rows use their original two 60-second trials. The generator shared the host with Docker.

The observed worker cgroup high-water mark during the formal comparisons was 659 MiB under a 1,536 MiB limit. The separate ONNX equivalence probe executed batches of 1, 4, 8, 16, and 32 with the same expected labels and a maximum confidence difference of 0. That probe measured 659 MiB against the same limit.

All 30 measured trials reconciled to gateway counters. The generator dropped zero iterations and the golden-label checks had zero mismatches. The short screening warmups validated serving, with latency gates enforced on measured intervals.

- [Frozen Stage 3 direct baseline](../stage3-arm64/README.md)
- [Screen results](screen/trials.csv) · [Formal results](formal/trials.csv) · [Formal metadata](formal/manifest.json)
- [Worker equivalence proof](worker-equivalence.json) · [Raw evidence archive](raw-evidence.tar.gz) · [Raw trial hashes](formal/raw-sha256.txt)

The original trials and checksummed Docker image export are retained under `.relay/` on SSK. To reproduce the published data from the archive, run the Stage 4 audit on the extracted `screen` and `formal` directories.
