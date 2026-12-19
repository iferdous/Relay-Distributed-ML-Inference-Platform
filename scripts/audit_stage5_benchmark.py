"""Reconcile Stage 5 policy trials with gateway counters and emit compact evidence."""

import argparse
import csv
import hashlib
import itertools
import json
from pathlib import Path

from audit_stage3_baseline import prometheus_counts, prometheus_delta
from run_stage3_baseline import summarize, write_json
from stage5_faults import analyze, parse


def series_delta(after, before, prefix, *labels):
    return sum(value - before.get(key, 0) for key, value in after.items()
               if key.startswith(prefix) and all(label in key for label in labels))


def histogram_bound(after, before, name):
    buckets = {}
    for key, value in after.items():
        if key.startswith(name + '_bucket{le="'):
            bound = float(key.split('"')[1])
            buckets[bound] = value - before.get(key, 0)
    if not buckets.get(float("inf")):
        return None
    limit = .95 * buckets[float("inf")]
    return next(round(bound * 1_000, 2) for bound, count in sorted(buckets.items()) if count >= limit)


def audit(run, out):
    manifest = json.loads((run / "manifest.json").read_text())
    expected = {
        f"repeat-{repeat}_{condition}_{policy}_{rate}rps"
        for repeat, condition, policy, rate in itertools.product(
            range(1, manifest["repeats"] + 1), ("uniform", "slow-b"),
            ("round-robin", "least-outstanding"), manifest["rates"])
    }
    directories = {trial.name for trial in run.iterdir() if trial.is_dir()}
    if directories != expected:
        raise ValueError(f"Trial matrix mismatch: missing={expected - directories}, surplus={directories - expected}")
    rows, checksums = [], []
    for name in sorted(directories):
        trial = run / name
        rpt, condition, policy, rate = name.split("_")
        raw = trial / "metrics.json.gz"
        client = summarize(raw, manifest["duration_s"], manifest["gate"])
        gateway = prometheus_delta(trial)
        if gateway["terminal"] != client["issued"] or gateway["validated"] != client["issued"] or (
            gateway["overloaded"] != client["status_counts"].get("429", 0)
        ):
            raise ValueError(f"Client and gateway totals do not reconcile: {name}")
        if client["dropped_iterations"] or client["golden_mismatches"]:
            raise ValueError(f"Generator drop or model mismatch in {name}")
        before = prometheus_counts(trial / "gateway-before.prom")
        after = prometheus_counts(trial / "gateway-after.prom")
        stats = {}
        for worker in ("worker-a", "worker-b"):
            worker_label = f'worker="{worker}"'
            stats[f"{worker}_first_items"] = int(series_delta(
                after, before, "relay_route_items_total{", worker_label, 'attempt="1"'))
            stats[f"{worker}_first_batches"] = int(series_delta(
                after, before, "relay_route_attempts_total{", worker_label, 'attempt="1"'))
            stats[f"{worker}_retry_items"] = int(series_delta(
                after, before, "relay_route_items_total{", worker_label, 'attempt="2"'))
            stats[f"{worker}_pushback"] = int(series_delta(
                after, before, "relay_route_attempts_total{", worker_label, 'code="ResourceExhausted"'))
        if sum(stats[f"{worker}_first_items"] for worker in ("worker-a", "worker-b")) > gateway["admitted"]:
            raise ValueError(f"First attempts exceed admissions: {name}")
        count = client.pop("status_counts")
        rows.append({
            "repeat":int(rpt.removeprefix("repeat-")), "condition":condition, "policy":policy,
            "offered_rps":int(rate.removesuffix("rps")), **client,
            **{f"http_{code}":count.get(code,0) for code in ("200","429","503","504")},
            "http_other":sum(n for code, n in count.items() if code not in ("200","429","503","504")),
            "gateway_admitted":gateway["admitted"],
            "capacity_wait_p95_bucket_ms":histogram_bound(after,before,"relay_batcher_capacity_wait_seconds"),
            "formation_p95_bucket_ms":histogram_bound(after,before,"relay_batcher_formation_seconds"),
            **stats,
        })
        checksums.append(f"{hashlib.sha256(raw.read_bytes()).hexdigest()}  {raw.relative_to(run)}")
    out.mkdir(parents=True, exist_ok=True)
    with (out / "trials.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    (out / "raw-sha256.txt").write_text("\n".join(checksums) + "\n")
    write_json(out / "manifest.json", manifest)


def audit_drills(run):
    published = json.loads((run / "drills.json").read_text())
    for report in published:
        def timestamp(field):
            return parse(report[field]) if report[field] else None

        name = report["drill"]
        out = run / name
        check = analyze(
            out, name, timestamp("started_utc"), timestamp("trigger_utc"), timestamp("restart_utc"),
            timestamp("readyz_503_utc"), report["victim_active_at_trigger"],
            json.loads((out / "queue-samples.json").read_text()), report["worker_memory_peak_bytes"],
        )
        if check != report:
            raise ValueError(f"Published incident summary does not reproduce from raw evidence: {name}")
    print(f"Reproduced {len(published)} incident summaries from raw evidence.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--drills", type=Path, help="Also reproduce incident summaries from raw gateway and k6 logs.")
    args = parser.parse_args()
    audit(args.input, args.output)
    if args.drills:
        audit_drills(args.drills)
