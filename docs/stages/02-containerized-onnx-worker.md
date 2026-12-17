# Stage 02 — Serve one ONNX model in a container

[Previous — Serving contract and benchmark](01-contract-and-benchmark-design.md) · [Next — Go gateway and baseline](03-go-gateway-and-baseline.md)

**Outcome.** The Python worker loads one trusted model, proves output correctness, and reports readiness after warmup. A clean Docker build repeats that behavior on the selected CPU architecture. The Stage 1 model manifest and fixtures are inputs to this stage.

## Pin the model bundle

Create a manifest naming the model and immutable version, source and license, ONNX opset, execution provider, artifact digest, tokenizer file digests, input tensor names and types, maximum sequence length, output names and dimensions, label mapping, and preprocessing revision. Keep fixtures or artifacts out of the image when their license calls for a separate download. Cache only files verified against the manifest.

Inspect the exported graph and run a smoke forward pass. Verify the batch axis is dynamic if you intend to enable batching later. Start with a fixed padded sequence length and batch size one. A dynamic batch dimension and a fixed per-item shape can coexist. If you must re-export, compare it against the source model before adopting it. Record new hashes whenever the export or tokenizer changes.

Pin ONNX Runtime and tokenizer versions and use the CPU execution provider for the reference. Check ONNX Runtime and tokenizer wheels for the target architecture. If a container needs CPU emulation, record it and keep those results separate from native results. [ONNX Runtime Python quickstart](https://onnxruntime.ai/docs/get-started/with-python.html)

## Give the worker a single execution pipeline

1. **Load and verify once.** At startup, verify the bundle, check required input and output names, open one runtime session for the deployed model version, and reject unsupported or corrupt artifacts before readiness.
2. **Validate inputs.** Enforce model-specific limits at the worker in addition to later gateway checks. The tokenizer applies the manifest's padding, truncation, and special-token settings. Create tensors using the exact shape and dtype declared by the model. Preserve request IDs independently of tensor order so later batches can return the right items.
3. **Run ONNX and format the result.** Call the runtime with named tensors and translate logits to the declared output. Use the pinned label order and stable numerical postprocessing. Validate output rank, batch dimension, and finite values. If the output shape disagrees with the manifest, treat it as a worker or artifact fault.
4. **Warm the full path.** Run a representative sample through preprocessing, inference, and postprocessing before readiness. Warmup records should have their own outcome and timing. Synthetic warmup calls never count as user predictions.
5. **Expose health state.** Readiness means the declared model is loaded, warmed, and allowed to accept work. A serving process can be alive while startup is running. During drain, turn readiness off first and stop new admission. Separate liveness from downstream registry or storage availability.

Use an internal worker method shaped as `infer(items) -> results` from the beginning. In this stage the caller passes one item. The same method can later accept compatible batches and return one typed result per item. Keep runtime threading and worker concurrency independently configurable. Multiple sessions or too many runtime threads can compete for the same CPU quota. Begin with conservative settings, measure both, and pin them for the baseline. [ONNX Runtime threading](https://onnxruntime.ai/docs/performance/tune-performance/threading.html)

## Package and operate the container

Use a pinned base image and dependency lock, copy only what the runtime needs, and run the service as a non-root user. Mount the bundle read-only or populate a controlled cache during startup. Verify a digest before moving a downloaded artifact into that cache. Avoid arbitrary Python model code and custom operators in the first runtime contract. Set maximum artifact, tensor and input sizes and cap memory and CPU.

Document the image tag, runtime command, expected configuration, and readiness check. Provide a direct worker smoke command or a fixture runner before the public gRPC path exists. Keep diagnostics free of raw input text or tokens. Logs can include model and version, artifact digest prefix, startup phase, failure class, request ID and duration.

Measure these independently:

| Metric | Start and stop point | What it helps diagnose |
| --- | --- | --- |
| Cold startup | Worker process start to ready | Artifact load, session initialization and warmup. |
| Preprocessing | Validation and tokenization start to tensor construction | Input-length and tokenizer cost. |
| Inference | Entry to return of the runtime call | Model execution under the pinned runtime settings. |
| Postprocessing | Runtime return to validated output | Shape checks, mapping and conversion. |
| Memory and CPU | Sample across startup, warm traffic and sustained work | Resource ceilings and the cost of additional replicas. |

Take a cold sample and a distinct warm sample. Record warmup inputs and number of iterations. These are worker measurements. Stage 3 measures client-visible latency including the gateway and network path.

## Exercise failure cases

| Test | Required behavior |
| --- | --- |
| Same artifact and text replayed | Stable label and confidence within a documented tolerance. |
| Corrupt artifact or tokenizer digest | Startup reports a clear error and readiness remains false. |
| Wrong dtype, output shape, label map, or incompatible ONNX export | Contract validation or smoke inference rejects the bundle. |
| Oversized UTF-8 text or empty text | Worker follows the public limits and returns a typed validation error. |
| Long but permitted text | Truncation follows the manifest and exposes a truncation flag to internal telemetry. |
| Batch axis tested with two compatible rows | Output has two corresponding rows and agrees with size-one runs within tolerance. |
| Concurrent work near capacity | The worker remains inside configured concurrency and memory limits. |
| Startup interrupted | The next attempt reloads or downloads cleanly and never treats a partial cache entry as verified. |

## Verify before advancing

- [ ] A clean, repeatable Docker build runs the pinned model on the intended CPU architecture.
- [ ] Golden fixtures and invalid-input tests run through the same worker path that will serve predictions.
- [ ] The worker exposes distinct startup, ready, and draining behavior. A broken bundle never becomes routable.
- [ ] The benchmark notes record CPU/RAM limits, actual runtime threads, artifact and tokenizer digests, startup time, and warm inference distributions.

**Keep.** Worker image definition, artifact manifest, golden fixture output, and a standalone worker profile. Stage 3 wraps this exact worker behind Go and gRPC.

**Further reading.** [ONNX Runtime model validation](https://onnxruntime.ai/docs/#model-validation) · [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/)
