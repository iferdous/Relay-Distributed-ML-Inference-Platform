# Monitor sentiment drift

Relay compares the distribution of completed predictions with a pinned reference. In the lab, unusually long product feedback makes the tokenizer discard more text and changes what the model sees. The design separates model serving from observation so that collector outages never have to stop inference.

## Run the monitor

Start the dedicated [Kubernetes lab](../stage6/README.md) and warm `sentiment/v1`. From the repo root:

```sh
bash scripts/stage9_up.sh
python3 scripts/stage9_monitor.py
```

The gateway flag `--drift` opts into collection. The monitor uses two private per-pod port-forwards and writes SQLite at `.relay/stage9/drift.sqlite`. Stop the monitor before running the replay, which uses the same port-forwards. Restart it after replacing a gateway pod to discover the new names. If a source disappears during observation, missing coverage is recorded and its window cannot trigger or recover an alert.

With the [Stage 7 monitoring services](../stage7/README.md) available, run `bash scripts/console.sh` in another terminal and open the **Drift** tab. To read drift history without those services, build and run the [standalone console](../../docs/demo.md#fastest-path). The window lists the reference ID, time and sample count. Select a recent window to inspect its side-by-side histograms, divergence and threshold. The alert history records the opening window and the recovery. The console reads SQLite without a write connection. A stale history indicator appears when the latest result is over a minute old. Set `RELAY_DRIFT_DB` before starting the console to display a recorded replay's database.

## What is measured

| Feature | Definition |
|---|---|
| Length | Unicode code points after public input validation and before tokenization. Bins are 0–63, 64–159, 160–399, and 400+. |
| Truncation | The final worker response reports whether its 128-token input limit discarded text. |
| Prediction mix | Verified final `negative` or `positive` class. |
| Coverage | All configured gateways must provide compatible snapshots. The completion fraction divides successful logical predictions by validated arrivals scoped to the same release and cohort. |

The gateway counts eligible arrivals before admission. An HTTP success contributes its summaries once, using the arrival window. Failed retries, failed predictions, worker warmup and embedding responses contribute no sentiment features. The drift path stores no text, token IDs, user IDs, request IDs, confidence values or vectors. The collector uses deterministic 100% sampling of successful eligible calls. It places reduced events on a 512-entry queue without waiting. A full queue or exceeded version capacity increments a drop counter and invalidates affected open windows conservatively.

Each gateway process exposes the preceding 11 closed UTC windows on the private telemetry listener. The collector waits four seconds after each 20-second interval. It records boot identity and rejects partial startup windows, duplicate processes, version/schema mismatches, drops, and unsettled queues. It seals a window once. Late results do not rewrite a decision. A missed poll leaves an explicit time gap in the history and breaks a crossing streak. A restarted monitor retains finalized windows and alert state through SQLite. Replay of the same source and window cannot multiply counts or alerts. Local aggregate history expires after seven days, and open alerts remain available until recovery.

## Policy

1. Require both gateways, matching histogram totals, at least 40 successful samples and at least 90% of validated demand completing. A release without a matching reference is marked `unreferenced`.
2. Score each feature with **base-2 Jensen–Shannon divergence**, in the range 0–1. The square root is the related Jensen–Shannon distance. [SciPy definition](https://docs.scipy.org/doc/scipy/reference/generated/scipy.spatial.distance.jensenshannon.html)
3. Require the same feature to meet or exceed its threshold in two consecutive eligible windows. Keep one alert open for the shift and record recovery after two consecutive below-threshold windows. Weak or missing evidence breaks streaks and cannot close an open alert.
4. Keep drift independent of canary promotion and rollback. Inspect changes in input sources, tokenizer, serving release and completion ratio. Assess prediction quality separately with labels or outcomes.

The checked-in reference uses 12 synthetic examples scored by pinned FP32 DistilBERT. Its tokenizer hashes, feature revision, corpus hash and cohort rules are explicit. Each of the three thresholds uses 400 seeded null-window resamples with a 99th-percentile rule, a margin and a minimum effect size. This lab calibration does not estimate production false-alert rates. Rebaseline explicitly with a reviewed corpus and an appropriate serving version.

## Reproduce the evidence

```sh
PYTHONPATH=. python3 scripts/stage9_reference.py --bundle .relay/models/sentiment-v1 --output .relay/stage9/reference.json
PYTHONPATH=. python3 scripts/stage9_replay.py .relay/stage9/my-replay
PYTHONPATH=. python3 scripts/audit_stage9.py .relay/stage9/my-replay/run.json
```

The replay directs synthetic requests to each gateway individually. It opens a fresh SQLite connection for each sealed window and tests duplicate replay. The missing-source phase withholds one snapshot while both gateways still serve requests. [Measured run](../../benchmarks/stage9/README.md)
