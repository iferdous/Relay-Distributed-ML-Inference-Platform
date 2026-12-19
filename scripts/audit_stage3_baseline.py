"""Reconcile raw k6 results with gateway counters and export a compact baseline."""

import argparse
import bisect
import gzip
import hashlib
import json
import shutil
from collections import Counter
from datetime import datetime
from itertools import accumulate
from pathlib import Path

from run_stage3_baseline import summarize, write_json


def prometheus_counts(path):
    values = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#"):
            name, value = line.rsplit(" ", 1)
            values[name] = float(value)
    return values


def prometheus_delta(trial_dir):
    before = prometheus_counts(trial_dir / "gateway-before.prom")
    after = prometheus_counts(trial_dir / "gateway-after.prom")

    def delta_metric(prefix):
        return int(sum(value - before.get(key, 0) for key, value in after.items() if key.startswith(prefix)))

    if after.get("relay_gateway_inflight") != 0:
        raise ValueError(f"Outstanding requests after {trial_dir.name}")
    return {
        "terminal": delta_metric("relay_gateway_requests_total{"),
        "validated": delta_metric("relay_valid_prediction_requests_total{"),
        "admitted": delta_metric("relay_gateway_admitted_total"),
        "overloaded": delta_metric('relay_gateway_requests_total{outcome="overloaded"'),
    }


def trace_phases(raw, stages):
    limits = list(accumulate(int(stage["duration"].removesuffix("s")) for stage in stages))
    windows = [Counter() for _ in stages]
    started = None
    with gzip.open(raw, "rt") as stream:
        for line in stream:
            event = json.loads(line)
            if event["type"] != "Point":
                continue
            point, metric = event["data"], event["metric"]
            if started is None and metric != "relay_issued":
                continue
            stamp = datetime.fromisoformat(point["time"])
            if started is None:
                started = stamp
            elapsed = max(0, (stamp - started).total_seconds())
            phase = min(bisect.bisect_right(limits, elapsed), len(stages) - 1)
            if metric in ("relay_issued", "relay_valid_prediction", "dropped_iterations", "relay_timely_predictions"):
                windows[phase][metric] += int(point["value"])
            if metric == "http_reqs" and point.get("tags", {}).get("status") == "429":
                windows[phase]["http_429"] += int(point["value"])
    return [
        {"start_s": 0 if index == 0 else limits[index - 1], "end_s": limits[index], **stage, **counts}
        for index, (stage, counts) in enumerate(zip(stages, windows, strict=True))
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--steady-only", action="store_true", help="Audit a supplemental steady sweep without a trace.")
    args = parser.parse_args()
    manifest = json.loads((args.run / "manifest.json").read_text())
    summary = json.loads((args.run / "summary.json").read_text())
    assert manifest["source_commit"] == summary["source_commit"] and not manifest["git_dirty"]
    assert manifest["steady_seconds"] == int(manifest["workload"]["generator"]["steady_duration"].removesuffix("s"))
    assert len(summary["trials"]) == len(manifest["rates"]) * manifest["trials_per_rate"]
    assert Counter(t["offered_rps"] for t in summary["trials"]) == dict.fromkeys(manifest["rates"], manifest["trials_per_rate"])
    if not args.steady_only:
        assert summary["trace"] is not None

    reconciliation = {}
    raw_checksums = []
    trials = summary["trials"] + ([summary["trace"]] if summary["trace"] else [])
    for trial in trials:
        directory = args.run / trial["trial"]
        raw = directory / "metrics.json.gz"
        recalculated = summarize(raw, trial["duration_s"], manifest["workload"]["thresholds"])
        for key, value in recalculated.items():
            assert trial[key] == value, (trial["trial"], key, value)
        server = prometheus_delta(directory)
        assert server["terminal"] == trial["issued"] == server["validated"], (trial["trial"], server)
        assert server["overloaded"] == trial["status_counts"].get("429", 0), (trial["trial"], server)
        assert trial["golden_mismatches"] == trial["dropped_iterations"] == 0, trial["trial"]
        reconciliation[trial["trial"]] = server
        with raw.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        raw_checksums.append(f"{digest}  {trial['trial']}/metrics.json.gz")
    if not args.steady_only:
        assert summary["highest_passing_offered_rps"] is not None
        assert summary["first_missed_offered_rps"] is not None

    phases = []
    if summary["trace"]:
        phases = trace_phases(args.run / summary["trace"]["trial"] / "metrics.json.gz", manifest["workload"]["trace"])
        assert sum(p.get("relay_issued", 0) for p in phases) == summary["trace"]["issued"]
    args.output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(args.run / "manifest.json", args.output / "manifest.json")
    # Publish canonical LF; the retained raw run may use the CSV dialect's CRLF.
    (args.output / "steady.csv").write_text((args.run / "steady.csv").read_text())
    summary["server_reconciliation"] = reconciliation
    summary["trace_phases"] = phases
    summary["trace_phase_method"] = (
        "Offsets use the first issued request as time zero. Outcomes are assigned by emission time, "
        "so a request issued near a boundary can complete in the next phase."
    )
    write_json(args.output / "summary.json", summary)
    (args.output / "raw-sha256.txt").write_text("\n".join(raw_checksums) + "\n")
    print(f"Audited {len(reconciliation)} trials against raw k6 samples and gateway counters.")


if __name__ == "__main__":
    main()
