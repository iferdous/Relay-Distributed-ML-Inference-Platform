# Showcase verification

The showcase adds a local observer, TypeScript interface, comparative figures, demo harness and two Prometheus signals. It preserves the HTTP inference contract, deployment intents and worker protobuf. The application counters measure gateway-success latency ≤250 ms and configured batch cap. The console computes mean utilization as dispatched items divided by the sum of configured capacity over dispatched batches.

## Fresh observations

| Check | Outcome |
|---|---|
| Clean revision control | Two new 60-second trials at 4 offered/s on revision `33623cc`. All 481 predictions were valid and timely. p50 74/71 ms, p95 89/90 ms, p99 108/135 ms. The baseline auditor reconciled raw k6 events to gateway counters with zero drops or golden mismatches. |
| Initial Compose control | Two 60-second trials at 4 offered/s. 241/241 and 240/240 valid and timely. p50 69/71 ms, p95 89/88 ms, p99 116/103 ms. No generator drops or mismatched golden labels. |
| Live multi-model demo | Initial sentiment returned positive, MiniLM returned 384 components. Across twelve four-call waves during one embedding pod replacement, 48/48 returned 200. The deployment recovered both ready replicas. |
| Browser | Six views rendered in Chrome. Tested trial filtering, both real model submissions, registry inventory, worker telemetry, simulation stepping and a 390-pixel viewport. |
| Reanalysis | Replayed the 13 Stage 3 trials, all 30 Stage 4 trials, the 16 Stage 5 routing trials and four incident summaries. Published CSVs reproduced. Stage 7 client and cluster samples reproduced the published comparison JSON byte for byte. Archives with published bundle-level SHA-256 checksums for Stages 5, 6 and 7 passed verification. |

The fresh control used macOS 26.6.2 on Apple M3, 16 GiB physical memory, an 8-CPU 7.75 GiB Linux ARM64 Docker VM, native k6 on the host, one 2-vCPU FP32 CPU worker with two ONNX threads and one slot, cap one and a 0.5-vCPU gateway. Each trial used a three-second warmup and default 25–120 VUs. The local kind lab was also running. This confirms the earlier passing 4 RPS point. The different image and host state preclude attributing the latency difference to a particular change.

[Clean control CSV](../benchmarks/showcase/clean-control.csv) · [Clean raw data and auditor outputs](../benchmarks/showcase/clean-control.tar.gz)

The initial run took place with uncommitted dashboard edits. Its raw events reconcile, but the standard auditor requires a clean source revision. Both pairs are retained.

[Initial control CSV](../benchmarks/showcase/control.csv) · [Manifest, raw k6 events and counter snapshots](../benchmarks/showcase/control.tar.gz) · [Demo event and response log](../benchmarks/showcase/pod-replacement.jsonl)

## Validation commands

```sh
go test -race ./...
go vet ./...
python -m unittest discover -s tests
RELAY_MODEL_DIR=.relay/models/sentiment-v1 python -m unittest discover -s worker/tests
python -m unittest discover -s dashboard
python tests/k6_smoke.py
npm --prefix dashboard run check
npm --prefix dashboard run build
npm --prefix dashboard run test:browser
bash -n scripts/console.sh
docker compose up -d --build --wait
python3 scripts/stage3_smoke.py http://127.0.0.1:8080
python3 scripts/run_stage3_baseline.py --rates 4 --repeat 2 --duration 60 --skip-trace
docker compose down
```

Use the Python dependencies and k6 version from the [stage workflows](../.github/workflows/). The reference Compose image build, gateway rollout on kind, and server-side dry-run validation of the Stage 6/7 Kubernetes resource manifests were exercised in the lab. The fresh control and pod replacement supplement the earlier full matrices. The console screenshot and GIF are real browser captures. Canary automation, drift alarms, independent-node uptime and billed cost remain open.

## Presentation assets

[Minimal project mark](../dashboard/mark.svg) · [Screenshot](media/console.png) · [Captured walkthrough](media/walkthrough.gif) · [Social preview](media/social-preview.png) · [Portfolio and About text](portfolio.md). Suggested milestone name: **Serving infrastructure showcase**. The public repository name, license selection and release publication are owner decisions.
