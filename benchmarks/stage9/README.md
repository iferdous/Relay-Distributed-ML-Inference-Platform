# Stage 9 input drift replay

The live replay detected a sustained input shift **44.011 seconds** after the first shifted window began. Two 20-second windows plus a four-second collection grace period account for almost all of that interval. The alert fired once and recovered after two ordinary windows.

[Console capture showing the triggering window](drift-console.png)

| Phase | Gateway outcomes | Drift outcome |
|---|---:|---|
| Normal, three windows | 216/216 HTTP 200 | Three stable windows and zero alerts |
| Long feedback, two windows | 144/144 HTTP 200 | Watch, then one alert. Truncation rose from 0% to 100%. |
| Normal restored, two windows | 144/144 HTTP 200 | Alert cleared after two stable windows |
| Sparse, one window | 8/8 HTTP 200 | Insufficient. Length crossed its threshold, but the sample gate blocked a decision. |
| One gateway snapshot withheld, one window | 72/72 HTTP 200 | Unhealthy coverage. The report identified one of two available sources. |

The two shift windows had base-2 Jensen–Shannon divergence of **0.6549** for input length, **1.0000** for truncation, and **0.3113** for prediction mix. The threshold was **0.08** per feature. The long phase repeated known synthetic feedback three times per request to force genuine tokenizer truncation. The signal confirms a change in observed inputs and output mix. Accuracy requires separately labeled evaluation.

## Method and scope

Two Go gateways and live `sentiment/v1` ONNX serving in one ARM64 kind cluster on an Apple M3. The host used Docker Desktop 29.5.2. The frozen reference used 12 original synthetic examples, the pinned FP32 DistilBERT model, and 128-token WordPiece preprocessing. The harness used two loopback Kubernetes port-forwards and paced 36 requests per gateway per 20-second ordinary window. The sparse window sent four per gateway. All nine windows issued **584 requests**, all HTTP 200. Normal p95 was 106.2 ms and the missing-snapshot phase had p95 of 112.2 ms. These are observations from a short replay on one node.

The same source/window was replayed twice and produced a single durable record. SQLite was reopened for each decision. The separate synthetic-null test used 120 seeded windows of 40 samples and observed zero false alerts. The reference used a separate seed for 400 calibration windows. The live ordinary windows deliberately preserved the fixture mixture. Production sensitivity and false-alert rates remain unmeasured. Version and schema separation were exercised by automated tests. The live replay used one serving release.

## Reproduce the decisions

```sh
(cd benchmarks/stage9 && shasum -a 256 -c live-run.json.sha256)
PYTHONPATH=. python3 scripts/audit_stage9.py benchmarks/stage9/live-run.json
```

[Reference manifest](../../fixtures/sentiment/drift-reference.json) · [Raw aggregate replay](live-run.json) · [Recomputed decisions](summary.json) · [Operator runbook](../../deploy/stage9/README.md)
