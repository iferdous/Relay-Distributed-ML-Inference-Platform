# Stage 03 — Put the Go gateway in front and freeze the baseline

[Previous — Containerized ONNX worker](02-containerized-onnx-worker.md) · [Next — Dynamic batching](04-dynamic-batching.md)

**Outcome.** One Go gateway and one Python worker serve the public HTTP API over an internal gRPC hop. Save the performance profile of this route with batch size one, fixed capacity, and no retry. All later performance comparisons can reuse the same path and change one policy at a time.

## Define the HTTP-to-gRPC boundary

In Go, authenticate and validate the HTTP request, resolve the model version, enforce the request deadline, and format the response. In Python, validate the resolved model and schema again, build tensors, run ONNX, and return predictions. Make the protocol explicit enough for both sides to reject version or schema mismatches.

A workable gRPC message design:

| Message | Fields that need stable semantics |
| --- | --- |
| `PredictBatchRequest` | Model name, concrete version, schema or adapter revision, and repeated items. |
| `PredictItem` | Request ID, typed model input, and optional metadata needed by inference. Request IDs must be unique within a batch. |
| `PredictBatchResponse` | Model name, serving version, and per-item results keyed by request ID. |
| `PredictItemResult` | Request ID, typed prediction or typed per-item failure, plus approved internal timing and feature summaries where useful. |

Use gRPC status for whole-RPC failures such as an unavailable worker. Per-item errors let a later batch return valid results for its other members. Define units and replacement rules for every optional field. Generate both stubs from the same checked-in schema and pin the generators. Treat additive fields as compatible. Reserve retired field numbers instead of reusing them. Use typed payloads for the first two model families and avoid coupling the contract to Python object serialization. [Protocol Buffers compatibility guidance](https://protobuf.dev/best-practices/dos-donts/)

## Implement the normal request path

1. **At ingress**, accept a bounded JSON body, validate content type and schema, establish a server-generated ID, and create the effective deadline from the server cap and any supported shorter client deadline. Reject invalid input before enqueuing or calling the worker. Carry only necessary context across the hop.
2. **Resolve the version** once. Start with a static mapping from `sentiment` to `v1` and one worker endpoint. The response includes `v1` as the actual serving version. A future registry and canary replace version selection while retaining the rest of the call.
3. **Propagate the remaining deadline** into the outbound RPC. Client disconnect should cancel queued work or a size-one RPC. Cancellation of an already running ONNX call may not interrupt compute in every runtime setup. Measure the actual worker behavior and retain the concurrency cap while any call still occupies resources. [gRPC deadlines](https://grpc.io/docs/guides/deadlines/) · [gRPC cancellation](https://grpc.io/docs/guides/cancellation/)
4. **Reuse connections.** Give the worker a long-lived gRPC client connection. Set HTTP read and header timeouts, body and message caps, and a bounded number of admitted calls. Expose Go readiness, driver liveness, and internal metrics separately from prediction routes.
5. **Verify the response.** Check that the response contains exactly one result with the dispatched request ID and the expected model version. Treat an unexpected or missing result as a worker protocol fault. Translate transport failures to the Stage 1 HTTP envelope and keep worker diagnostic details out of public errors.

Stand up a Docker Compose configuration with the gateway, one worker, and a local-only telemetry path. Add an integration target that makes a valid HTTP request, checks a golden prediction and serving version, and exercises worker-unavailable and timeout behavior.

## Instrument the request before tuning it

- At the client, measure round-trip time and response correctness by endpoint, version and outcome. Verify the contract on every benchmark response. Check golden predictions for a known subset with a reproducible sampling rule.
- At the gateway, count valid demand before admission, admitted work, overload rejections and all terminal outcomes. Keep count of queued and in-flight work later. Record latency histograms through client handling and worker RPC. Emit timestamps on a shared clock basis for incident correlation and use monotonic elapsed-time measurements where available.
- At the worker, publish startup, preprocessing, execution, postprocessing and active calls. Correlate a request with structured logs using its ID. Keep metric labels bounded by known models, versions, outcomes, and routes. Store IDs in sampled logs or traces to avoid an unbounded metrics series.
- At the generator, capture scheduled arrivals, issued traffic, and dropped iterations. If the generator shares a host with the server, allocate it independently where possible and document contention. [Prometheus histograms](https://prometheus.io/docs/practices/histograms/)

## Run and freeze the comparison control

Run a low-load correctness case, then sweep offered rates from quiet through saturation using the same open-arrival setup defined in Stage 1. At each rate, warm up separately, repeat the run, and retain the measurement interval. Save the first point that misses the SLO, along with the highest measured passing point. Stage 10 will repeat primary comparisons at least three times and publish the spread.

Record the source commit, container digests, CPU/RAM limits, runtime threads, fixture hash, warmup and duration, baseline policy settings, and generator configuration in a run manifest. After the pilot, freeze the latency budget, success threshold, and reference workload before comparing optimizations. When a later runtime or model change is necessary, rerun the control and assign a new comparison identity.

## Verify before advancing

- [ ] The documented command brings up the Compose environment. CI checks a real HTTP-to-gRPC call and asserts the serving version.
- [ ] Invalid, oversized, unavailable, and timed-out requests reach the documented outcomes. Logs identify the failure category without raw request data.
- [ ] The Go gateway has one outcome per issued call and surfaces enough client and server telemetry to explain saturation.
- [ ] The baseline configuration can still run after dynamic batching is introduced. The measured curve and its raw data are saved before tweaking it.

**Keep.** Versioned API definitions, Compose setup, smoke tests, and a baseline run directory with the manifest, raw metrics, and a short interpretation.

**Further reading.** [gRPC status codes](https://grpc.io/docs/guides/status-codes/) · [k6 open-arrival testing](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/open-vs-closed/)
