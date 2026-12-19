"""Verify a real multi-item RPC from concurrent public HTTP predictions."""

import argparse
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.request import urlopen

from stage3_smoke import request, wait_ready

BATCH_COUNT = re.compile(r"^relay_batcher_batch_size_count ([0-9.e+]+)$", re.MULTILINE)
SIZE_ONE = re.compile(r'^relay_batcher_batch_size_bucket\{le="1"\} ([0-9.e+]+)$', re.MULTILINE)


def multi_batches(metrics):
    with urlopen(metrics, timeout=2) as stream:
        text = stream.read().decode("utf-8")
    total, singles = BATCH_COUNT.search(text), SIZE_ONE.search(text)
    if total is None or singles is None:
        raise RuntimeError("Missing scheduler metrics.")
    return float(total[1]) - float(singles[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("metrics")
    args = parser.parse_args()
    wait_ready(args.base)
    before = multi_batches(args.metrics)
    arrivals = Barrier(4)
    samples = (
        ("I love this product. It works perfectly and the service was excellent.", "positive"),
        ("This product is terrible. It broke immediately and I regret buying it.", "negative"),
    )

    def predict(index):
        text, expected = samples[index % len(samples)]
        arrivals.wait(timeout=3)
        status, output = request(args.base, "/v1/models/sentiment/predict", {"text": text})
        assert status == 200, (status, output)
        assert output["version"] == "v1" and output["prediction"]["label"] == expected
        return output["request_id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(predict, range(4)))
    assert len(set(ids)) == len(ids)
    assert multi_batches(args.metrics) > before, "Concurrent calls did not create a multi-item RPC."
    print("Four concurrent predictions retained their IDs and expected labels through actual batching.")


if __name__ == "__main__":
    main()
