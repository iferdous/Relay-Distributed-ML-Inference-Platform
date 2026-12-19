# Stage 2 — CPU inference worker

The worker loads the digest-pinned [sentiment v1 bundle](../fixtures/sentiment/manifest.json) into a single ONNX Runtime CPU session. It verifies the bundle before reading the model, uses lowercase BERT WordPiece with a 128-token input, and warms the full prediction path before readiness. The model graph supports a dynamic batch axis. The private HTTP endpoint sends one item at a time and the internal `infer(items)` interface accepts up to four.

## Build and verify

Run from the repository root with Python 3.12 and Docker. Allow roughly 270 MB for the separate model download. The model stays outside the image and Git history.

```sh
python3 -m worker.bundle --dest .relay/models/sentiment-v1
docker build -f worker/Dockerfile -t relay-worker:stage2 .
RELAY_PROFILE_REQUESTS=60 bash scripts/stage2_container.sh
```

The script starts a non-root worker on a random loopback port with two vCPUs, 1.5 GiB RAM, a read-only root filesystem, and a read-only bundle. It validates the contract fixtures, sends a burst, then starts a second worker with a controlled digest mismatch. It stops its own containers and saves the probe output, startup log, and cgroup samples under `.relay/stage2-profile/`.

Use the same batch and lifecycle checks without Docker:

```sh
python3.12 -m venv .relay/venvs/stage2
.relay/venvs/stage2/bin/python -m pip install -r worker/requirements.txt
RELAY_MODEL_DIR=.relay/models/sentiment-v1 \
  TOKENIZERS_PARALLELISM=false OPENBLAS_NUM_THREADS=1 \
  .relay/venvs/stage2/bin/python -m unittest discover -s worker/tests -v
```

## Private worker interface

| Route | Behavior |
| --- | --- |
| `GET /healthz` | Reports the running process and its worker state. |
| `GET /readyz` | Returns 200 after verification and warmup. Returns 503 while starting, failed, or draining. |
| `POST /internal/predict` | Accepts a JSON object containing `text`. Returns the serving version, label, score, truncation flag, and phase timings. |

Start the worker directly with `python -m worker.http_service --bundle .relay/models/sentiment-v1`. The direct listener defaults to loopback on port 8081. ONNX Runtime defaults to two intra-op threads, one inter-op thread, and one admitted request at a time. Override `--threads` or `--concurrency` for experiments and record the change. Full capacity returns 429. A corrupt bundle stays failed and never admits inference. SIGTERM closes admission and allows already admitted requests to finish within the container's shutdown grace.

The next stage puts the Go gateway and gRPC contract in front of the same inference model. Use the [serving walkthrough](../docs/stages/03-go-gateway-and-baseline.md) for the platform baseline.

## Verified local profile

The [ARM64 profile](../benchmarks/stage2-local-arm64.json) records a cold startup and 60 sequential predictions after five HTTP warmup requests. This run reached readiness **636 ms** after model loading started. Warm ONNX inference was **55.7 ms p50** and **93.2 ms p95**. Peak container memory increased from about **660 MiB** at readiness to **673 MiB** after the probes and measured traffic. With one request slot, an eight-request burst returned one prediction and seven explicit overload responses.

These measurements cover the private worker endpoint on one machine. The Stage 3 benchmark will measure the full serving path.

Stage 4 can enable up to 32 items per gRPC call with `--max-batch-size 32`. The direct HTTP smoke endpoint continues to accept one input. See the [Stage 4 scheduler guide](../batcher/README.md).
