# Internal inference protocol

`relay.v1.Inference/PredictBatch` serves an immutable model version and schema revision. The stage 3 gateway routes only `sentiment/v1`, schema revision 1. Every call contains exactly one item. The response echoes model, version, revision, and the unique request ID. Timings cover the complete batch and use milliseconds. Whole-RPC failures use gRPC status. Item failures appear in the result and carry a bounded code.

Regenerate the checked-in bindings using Go 1.26 and Python 3.12:

```sh
python -m pip install -r proto/requirements.txt
bash scripts/generate_proto.sh
```

The script pins the Go plugins and uses the Python environment's `grpcio-tools`. Use an isolated virtual environment and set `GOBIN` to a project-local tool directory for externally stored checkouts.

Stage 5 adds `Inference.Describe` for private routing. The response identifies a worker process and advertises readiness, model, version, schema revision, input width, execution slots and the maximum items per batch. `PredictBatch` retains its existing contract.
