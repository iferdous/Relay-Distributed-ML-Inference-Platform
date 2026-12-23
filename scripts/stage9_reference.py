"""Rebuild the checked-in synthetic sentiment reference with pinned ONNX weights."""

import argparse
import hashlib
import json
import math
import random
from pathlib import Path

from drift.policy import BINS, MINIMUM, ROOT, SCHEMA, divergence, histogram, length_bin
from worker.bundle import load_manifest
from worker.inference import InferenceItem, SentimentModel

FIXTURE = ROOT / "fixtures/sentiment"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = FIXTURE / "replay.json"
    data = source.read_bytes()
    manifest = load_manifest(FIXTURE / "manifest.json")
    sha = hashlib.sha256(data).hexdigest()
    if sha != manifest["fixture_sha256"]["replay.json"]:
        raise ValueError("corpus digest differs from the pinned model manifest")
    items = [InferenceItem(row["id"], row["text"]) for row in json.loads(data)]
    output = SentimentModel(args.bundle, manifest, 2).infer(items)
    population = [
        (length_bin(i.text), int(p.truncated), int(p.label == "positive"))
        for i, p in zip(items, output.predictions, strict=True)
    ]
    reference = histogram(population)
    rng = random.Random(911)
    calibration = {k: [] for k in BINS}
    for _ in range(400):
        observed = histogram(rng.choices(population, k=MINIMUM))
        for k in BINS:
            calibration[k].append(divergence(reference[k], observed[k]))
    features = {}
    for k, labels in BINS.items():
        q99 = sorted(calibration[k])[math.ceil(0.99 * 400) - 1]
        features[k] = {
            "bins": labels,
            "counts": reference[k],
            "null_q99": round(q99, 6),
            "threshold": max(0.08, math.ceil((q99 + 0.01) * 100) / 100),
        }
    report = {
        "model": "sentiment",
        "version": manifest["version"],
        "schema": SCHEMA,
        "preprocessing_revision": manifest["runtime"]["preprocessing_revision"],
        "model_sha256": manifest["artifacts"]["onnx/model.onnx"],
        "tokenizer_sha256": {
            k: manifest["artifacts"][k] for k in ("tokenizer_config.json", "vocab.txt")
        },
        "source": "original synthetic examples in fixtures/sentiment/replay.json",
        "source_sha256": sha,
        "population": "all successful validated logical predictions; cohort assigned at gateway validation",
        "sample_count": len(population),
        "features": features,
        "calibration": {
            "seed": 911,
            "windows": 400,
            "samples_per_window": MINIMUM,
            "quantile": 0.99,
            "margin": 0.01,
            "floor": 0.08,
        },
    }
    report["id"] = (
        "sentiment-v1-"
        + hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()[:16]
    )
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
