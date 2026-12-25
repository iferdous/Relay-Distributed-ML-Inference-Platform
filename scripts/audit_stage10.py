"""Reproduce Stage 10 capacity, availability, and modeled cost from archived evidence."""

import argparse
import csv
import json
import math
from pathlib import Path
from statistics import mean, median

from audit_stage7 import arm as audit_arm
from audit_stage7 import integral, percentile, records, seconds
from run_stage3_baseline import ROOT, summarize, write_json
from run_stage7 import THRESHOLDS
from stage10_reliability import count

POLICY = ROOT / "benchmarks/stage10/experiment.json"
PRICING = ROOT / "benchmarks/stage10/pricing.json"


def load(path):
    return json.loads(path.read_text())


def extent(values):
    return {"median": median(values), "min": min(values), "max": max(values)}


def priced(run, rates, desired):
    fixed = rates["whole_node"]
    varying = rates["worker_only"]
    node_rate = fixed["monthly_usd"] / (fixed["normalization_hours"] * 3600)
    allocated_rate = (
        varying["vcpu"] * varying["per_vcpu_second_usd"]
        + varying["memory_gb"] * varying["per_gb_second_usd"]
    )
    node_seconds = run["duration_s"] * fixed["node_count"]
    node = node_seconds * node_rate
    worker = desired * allocated_rate
    timely = run["timely"]
    return {
        "node_seconds": node_seconds,
        "node_rate_usd_per_second": node_rate,
        "whole_node_usd": node,
        "whole_node_usd_per_million": node * 1e6 / timely if timely else None,
        "desired_replica_seconds": desired,
        "rated_vcpu_seconds": desired * varying["vcpu"],
        "rated_memory_gb_seconds": desired * varying["memory_gb"],
        "worker_rate_usd_per_replica_second": allocated_rate,
        "allocated_workers_usd": worker,
        "allocated_workers_usd_per_million": worker * 1e6 / timely if timely else None,
    }


def comparison(directory, plan, rates):
    pairs = []
    totals = {arm: [] for arm in ("fixed", "dynamic")}
    combined = []
    for i, order in enumerate(plan["orders"], 1):
        pair = {"number": i, "execution_order": order, "arms": {}}
        for mode in order:
            folder = directory / f"pair-{i}" / mode
            raw = folder / "metrics.json.gz"
            profile = load(folder / "profile.json")
            assert profile["phases"] == plan["trace"]
            run = audit_arm(folder)
            start = min(records(raw)[plan["trace"][0]["phase"]]["issued"])
            end = start + run["duration_s"]
            samples = [
                {**r, "epoch": seconds(r["time"])}
                for r in map(
                    json.loads, (folder / "timeline.jsonl").read_text().splitlines()
                )
                if "desired" in r and "ready" in r
            ]
            # Cover the exact load-clock horizon. Carry the last known value for
            # at most one short sampling interval at the end of the trace.
            assert samples[-1]["epoch"] >= end - 3
            if samples[-1]["epoch"] < end:
                samples.append({**samples[-1], "epoch": end})
            desired = integral(samples, "desired", start, end)
            ready = integral(samples, "ready", start, end)
            costs = priced(run, rates, desired)
            assert all(
                row["issued"]
                in (
                    row["offered_rps"] * p["seconds"],
                    row["offered_rps"] * p["seconds"] + 1,
                )
                for p, row in zip(plan["trace"], run["phases"].values(), strict=True)
            ), run["phases"]
            row = {
                "pair": i,
                "arm": mode,
                "started_epoch": start,
                "duration_s": run["duration_s"],
                "issued": run["issued"],
                "valid": run["valid"],
                "timely": run["timely"],
                "valid_rate": run["valid_rate"],
                "valid_per_s": run["valid"] / run["duration_s"],
                "goodput_per_s": run["goodput_per_s"],
                "p95_ms": run["p95_ms"],
                "p99_ms": run["p99_ms"],
                "passes_gate": run["passes_aggregate_gate"],
                "gateway_unobserved": run["unobserved_at_gateway"],
                "transport_errors": run["status_counts"].get("0", 0),
                "overload_429": run["status_counts"].get("429", 0),
                "deadline_504": run["status_counts"].get("504", 0),
                "dropped_iterations": run["dropped_iterations"],
                "golden_mismatches": run["golden_mismatches"],
                "ready_replica_seconds": round(ready, 3),
                "worker_cpu_seconds_approx": run["approx_worker_cpu_seconds"],
                "worker_peak_rss_mib": run["peak_worker_rss_mib"],
                "maximum_ready": run["maximum_ready"],
                "first_scale_to_warm_seconds": None,
                "lull_return_to_floor_s": run["lull_return_to_floor_s"],
                **costs,
            }
            assert not row["dropped_iterations"] and not row["golden_mismatches"]
            if mode == "dynamic" and run["first_ready_above_one_s"] is not None:
                row["first_scale_to_warm_seconds"] = round(
                    run["first_ready_above_one_s"] - run["first_desired_above_one_s"], 2
                )
            totals[mode].append(row)
            combined.append(row)
            pair["arms"][mode] = {
                "trial": row,
                "phases": run["phases"],
                "max_sample_gap_s": run["max_sample_gap_s"],
            }
        pairs.append(pair)
    fields = (
        "valid_rate",
        "valid_per_s",
        "goodput_per_s",
        "p95_ms",
        "p99_ms",
        "ready_replica_seconds",
        "desired_replica_seconds",
        "worker_cpu_seconds_approx",
        "worker_peak_rss_mib",
        "whole_node_usd",
        "whole_node_usd_per_million",
        "allocated_workers_usd_per_million",
    )
    summary = {
        mode: {
            key: extent(values)
            for key in fields
            if (values := [r[key] for r in rows if r[key] is not None])
        }
        for mode, rows in totals.items()
    }
    return pairs, summary, combined


def recovery(part, after, end, spec):
    width = spec["recovery_bucket_s"]
    count_required = spec["recovery_buckets"]
    for start in range(math.ceil(after), math.floor(end) - width * count_required + 1):
        good = []
        for i in range(count_required):
            a, b = start + i * width, start + (i + 1) * width
            outcomes = [v for t, v in part["outcomes"] if a <= t < b]
            latency = [v for t, v in part["latency"] if a <= t < b]
            good.append(
                len(outcomes) >= spec["recovery_min_requests_per_bucket"]
                and len(latency) == len(outcomes)
                and mean(outcomes) >= THRESHOLDS["success_rate"]
                and percentile(latency, 0.95) <= THRESHOLDS["p95_ms"]
            )
        if all(good):
            return round(start + width * count_required - after, 3)
    return None


def reliability(directory, spec):
    trials = {}
    for name in spec["scenarios"]:
        folder = directory / name
        event = load(folder / "incident.json")
        result = summarize(folder / "metrics.json.gz", event["duration"], THRESHOLDS)
        assert result == load(folder / "summary.json")
        assert not result["dropped_iterations"] and not result["golden_mismatches"]
        trace = records(folder / "metrics.json.gz")["sentiment"]
        start = min(trace["issued"])
        end = start + event["duration"]
        after = event["invoked_epoch"]
        assert start <= after < end
        probes = {}
        for kind in ("live", "ready"):
            seen = [
                row[kind]
                for row in load(folder / "probes.json")
                if start <= row[kind]["time"] < end
            ]
            assert seen
            ok = sum(p["status"] == 200 for p in seen)
            probes[kind] = {
                "ok": ok,
                "n": len(seen),
                "rate": ok / len(seen),
                "status": {
                    str(code): sum(p["status"] == code for p in seen)
                    for code in sorted({p["status"] for p in seen})
                },
            }
        target = event["target"]
        points = load(folder / "pods.json")
        detected = None
        if target:
            victim = target["name"]
            for point in points:
                if point["time"] < after or "pods" not in point:
                    continue
                pool = point["pods"]
                remaining = next((p for p in pool if p["name"] == victim), None)
                if (
                    not remaining
                    or not remaining["ready"]
                    or remaining["restarts"] > target["restarts"]
                ):
                    detected = round(point["time"] - after, 3)
                    break
            assert detected is not None, name
            if name == "worker_kill":
                assert any(
                    p["name"] == victim
                    and p.get("exit_codes", {}).get("inference") == 137
                    and p["restarts"] > target["restarts"]
                    for point in points
                    for p in point.get("pods", [])
                )
        trials[name] = {
            "start_epoch": start,
            "trigger_elapsed_s": round(after - start, 3),
            "trigger_to_detect_s": detected,
            "sampled_recovery_s": recovery(trace, after, end, spec),
            "probe": probes,
            **result,
            "unsuccessful_after_trigger": sum(
                not v for t, v in trace["outcomes"] if t >= after
            ),
            "minimum_ready_workers": min(
                count(p["pods"], "worker") for p in points if "pods" in p
            ),
            "minimum_ready_gateways": min(
                count(p["pods"], "gateway") for p in points if "pods" in p
            ),
        }
    return trials


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    plan, rates = load(POLICY), load(PRICING)
    pairs, summary, rows = comparison(args.raw / "capacity", plan, rates)
    incidents = reliability(args.raw / "reliability", plan["reliability"])
    args.output.mkdir(parents=True, exist_ok=True)
    write_json(
        args.output / "summary.json",
        {
            "plan": plan["id"],
            "pairs": pairs,
            "capacity": summary,
            "reliability": incidents,
        },
    )
    with (args.output / "cost.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
