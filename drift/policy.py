"""Pure, versioned Jensen–Shannon scoring for Relay's approved sentiment features."""

import hashlib
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "sentiment-distribution-v1"
WINDOW = 20
GRACE = 4
MINIMUM = 40
MIN_COMPLETION = 0.90
REFERENCE_PATH = ROOT / "fixtures/sentiment/drift-reference.json"
BINS = {
    "length": ("0–63", "64–159", "160–399", "400+"),
    "truncation": ("complete", "truncated"),
    "label": ("negative", "positive"),
}


def length_bin(text):
    return sum(len(text) >= edge for edge in (64, 160, 400))


def histogram(observations):
    counts = {name: [0] * len(labels) for name, labels in BINS.items()}
    for features in observations:
        for name, index in zip(BINS, features, strict=True):
            counts[name][index] += 1
    return counts


def divergence(left, right):
    """Base-2 divergence in [0, 1]. Zero-mass terms contribute zero."""
    left_total, right_total = sum(left), sum(right)
    if not left_total or not right_total:
        raise ValueError("both histograms must contain observations")
    score = 0.0
    for l, r in zip(left, right, strict=True):
        p, q = l / left_total, r / right_total
        midpoint = (p + q) / 2
        if p:
            score += p * math.log2(p / midpoint)
        if q:
            score += q * math.log2(q / midpoint)
    return min(1.0, max(0.0, score / 2))


def read_reference(path=REFERENCE_PATH):
    ref = json.loads(path.read_text())
    if ref["schema"] != SCHEMA or ref["model"] != "sentiment" or not ref["version"]:
        raise ValueError("unsupported drift reference contract")
    for k, labels in BINS.items():
        f = ref["features"][k]
        if f["bins"] != list(labels) or sum(f["counts"]) != ref["sample_count"]:
            raise ValueError("incompatible reference histogram")
        if not 0 < f["threshold"] <= 1 or any(
            type(x) is not int or x < 0 for x in f["counts"]
        ):
            raise ValueError("invalid reference threshold or counts")
    identity = hashlib.sha256(
        json.dumps({k: v for k, v in ref.items() if k != "id"}, sort_keys=True).encode()
    ).hexdigest()[:16]
    if ref["id"] != f"sentiment-{ref['version']}-{identity}":
        raise ValueError("drift reference digest differs from its ID")
    if ref["sample_count"] < 1:
        raise ValueError("empty reference")
    return ref


def score(start, version, counts, offered, available, expected, ref, previous):
    sample = sum(counts["length"])
    reference = ref if version == ref["version"] else None
    complete = sample / offered if offered else None
    state, reason = "stable", "within calibrated bounds"
    if (
        available != expected
        or any(sum(c) != sample for c in counts.values())
        or sample > offered
    ):
        state, reason = "unhealthy", "missing or incomplete gateway aggregates"
    elif not reference:
        state, reason = "unreferenced", "no reference for this serving version"
    elif offered and complete < MIN_COMPLETION:
        state, reason = "unhealthy", "too many eligible predictions did not complete"
    elif sample < MINIMUM:
        state, reason = "insufficient", "too few completed predictions"
    features = {}
    crossing = []
    for name, labels in BINS.items():
        prior = reference["features"][name] if reference else None
        value = divergence(counts[name], prior["counts"]) if prior and sample else None
        if state == "stable" and value is not None and value >= prior["threshold"]:
            crossing.append(name)
        features[name] = {
            "bins": list(labels),
            "current": counts[name],
            "score": value,
            "reference": prior["counts"] if prior else None,
            "threshold": prior["threshold"] if prior else None,
        }
    adjacent = previous.get("start") == start - WINDOW
    streak = {
        k: (previous.get("streak", {}).get(k, 0) if adjacent else 0) + 1
        for k in crossing
    }
    signal = [k for k in crossing if streak[k] >= 2]
    alert = previous.get("alert")
    recovery = False
    cleared = (
        (previous.get("clear_windows", 0) if adjacent else 0) + 1
        if state == "stable" and not crossing
        else 0
    )
    if signal:
        state, reason = "shifted", "two consecutive windows crossed the same threshold"
        if not alert:
            alert = {
                "key": f"{ref['id']}:{start - WINDOW}",
                "first_crossing": start - WINDOW,
                "features": signal,
            }
    elif crossing:
        state, reason = "watch", "first eligible threshold crossing"
    elif alert and cleared >= 2:
        recovery, alert = True, None
    return {
        "start": start,
        "end": start + WINDOW,
        "model": "sentiment",
        "version": version,
        "schema": SCHEMA,
        "reference_id": reference["id"] if reference else None,
        "sample_count": sample,
        "offered": offered,
        "completion_fraction": complete,
        "available_sources": available,
        "expected_sources": expected,
        "state": state,
        "reason": reason,
        "features": features,
        "streak": streak,
        "alert": alert,
        "clear_windows": cleared,
        "recovered": recovery,
    }
