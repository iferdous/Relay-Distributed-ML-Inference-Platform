"""Verify ONNX batch sizes over the private local gRPC connection."""

import json
from pathlib import Path
from time import monotonic

import grpc
from relay.v1 import inference_pb2 as pb
from relay.v1 import inference_pb2_grpc as rpc

SAMPLES = (
    ("I love this product. It works perfectly and the service was excellent.", "positive"),
    ("This product is terrible. It broke immediately and I regret buying it.", "negative"),
)


def predict(stub, items):
    request = pb.PredictBatchRequest(model="sentiment", version="v1", schema_revision=1)
    request.items.extend(
        pb.PredictItem(request_id=f"item-{i}", sentiment=pb.SentimentInput(text=SAMPLES[sample][0]))
        for i, sample in enumerate(items)
    )
    start = monotonic()
    response = stub.PredictBatch(request, timeout=20)
    assert (response.model, response.version, response.schema_revision) == ("sentiment", "v1", 1)
    assert [item.request_id for item in response.results] == [item.request_id for item in request.items]
    return response.results, (monotonic() - start) * 1_000


def main():
    with grpc.insecure_channel("127.0.0.1:50051") as channel:
        stub = rpc.InferenceStub(channel)
        single = [predict(stub, [sample])[0][0].sentiment for sample in range(len(SAMPLES))]
        records = []
        for size in (1, 4, 8, 16, 32):
            inputs = [i % len(single) for i in range(size)]
            results, elapsed = predict(stub, inputs)
            largest = 0
            for item, source in zip(results, inputs, strict=True):
                assert item.WhichOneof("outcome") == "sentiment"
                assert item.sentiment.label == SAMPLES[source][1] == single[source].label
                largest = max(largest, abs(item.sentiment.confidence - single[source].confidence))
            assert largest <= 1e-5, (size, largest)
            records.append({"items": size, "rpc_ms": round(elapsed, 3), "max_confidence_delta": largest})
        peak = int(Path("/sys/fs/cgroup/memory.peak").read_text())
        limit = int(Path("/sys/fs/cgroup/memory.max").read_text())
        assert peak < limit, (peak, limit)
        print(json.dumps({"batch_equivalence": records, "worker_peak_bytes": peak, "worker_limit_bytes": limit}, indent=2))


if __name__ == "__main__":
    main()
