"""Reconcile raw k6 outcomes with sampled cooling and capacity in the two lab arms."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import gzip
import json
import math
from pathlib import Path
from statistics import mean

from run_stage3_baseline import summarize, write_json
from run_stage7 import THRESHOLDS


def seconds(ts):
    return datetime.fromisoformat(ts).timestamp()


def records(path):
    phases = defaultdict(lambda: {"issued": [], "valid": [], "timely": [], "latency": [], "http": Counter(), "outcomes": []})
    with gzip.open(path, "rt") as source:
        for line in source:
            event = json.loads(line)
            if event["type"] != "Point":
                continue
            data = event["data"]
            tags = data.get("tags", {})
            tag = tags.get("scenario")
            if not tag:
                continue
            seen = phases[tag]
            t = seconds(data["time"])
            v = data["value"]
            metric = event["metric"]
            if metric == "relay_issued":
                seen["issued"].append(t)
            elif metric == "relay_valid_prediction":
                seen["valid"].append(v)
                seen["outcomes"].append((t, v))
            elif metric == "relay_timely_predictions":
                seen["timely"].append(v)
            elif metric == "relay_client_latency_ms":
                seen["latency"].append((t, v))
            elif metric == "http_reqs":
                seen["http"][tags.get("status", "unknown")] += int(v)
    return phases


def percentile(values, q):
    return sorted(values)[math.ceil(len(values) * q) - 1] if values else None


def integral(samples, label, start, end):
    assert samples[0]["epoch"] <= start and samples[-1]["epoch"] >= end - 3, (label, start, end)
    return sum(max(0, min(end, following["epoch"]) - max(start, current["epoch"])) * current.get(label, 0)
               for current, following in zip(samples, samples[1:]))


def recovery(peak, after, end):
    # Predeclared: two consecutive 8-second windows satisfy the frozen gate.
    for start in range(math.ceil(after), math.floor(end) - 16 + 1):
        windows = []
        for a, b in ((start, start + 8), (start + 8, start + 16)):
            valid = [v for t, v in peak["outcomes"] if a <= t < b]
            latency = [v for t, v in peak["latency"] if a <= t < b]
            windows.append(len(valid) >= 4 and len(valid) == len(latency)
                           and mean(valid) >= THRESHOLDS["success_rate"]
                           and percentile(latency, .95) <= THRESHOLDS["p95_ms"])
        if all(windows):
            return start + 16
    return None


def arm(path):
    saved = json.loads((path / "summary.json").read_text())
    duration = saved["duration_s"]
    raw = path / "metrics.json.gz"
    tested = summarize(raw, duration, THRESHOLDS)
    assert tested == {k: saved[k] for k in tested}
    missing = tested["issued"] - saved["validated_gateway_demand"]
    assert 0 <= missing <= tested["status_counts"].get("0", 0) + tested["status_counts"].get("503", 0)
    times = [{**sample, "epoch": seconds(sample["time"])}
             for sample in map(json.loads, (path / "timeline.jsonl").read_text().splitlines())
             if "desired" in sample and "ready" in sample]
    phases = records(raw)
    start = min(phases[saved["phases"][0]["phase"]]["issued"])
    offset = 0
    results = {}
    for spec in saved["phases"]:
        name, part = spec["phase"], phases[spec["phase"]]
        a, b = start + offset, start + offset + spec["seconds"]
        offset += spec["seconds"]
        n = len(part["issued"])
        assert n and len(part["valid"]) == len(part["latency"]) == sum(part["http"].values()) == n
        matching = [sample for sample in times if a <= sample["epoch"] < b]
        assert matching or spec["seconds"] <= 2
        results[name] = {
            "start_s": round(a - start, 2), "offered_rps": spec["rate"], "issued": n,
            "valid": int(sum(part["valid"])), "timely": int(sum(part["timely"])),
            "goodput_per_s": round(sum(part["timely"]) / spec["seconds"], 3),
            "p95_ms": percentile([value for _,value in part["latency"]], .95),
            "p99_ms": percentile([value for _,value in part["latency"]], .99),
            "http": dict(part["http"]), "max_sampled_desired": max((m.get("desired", 0) for m in matching), default=None),
            "max_sampled_ready": max((m.get("ready", 0) for m in matching), default=None),
        }
    peakstart = start + results["peak"]["start_s"]
    peakend = peakstart + next(r["seconds"] for r in saved["phases"] if r["phase"] == "peak")
    first_up = next((t["epoch"] for t in times if t["epoch"] >= start and t.get("desired", 0)>1), None)
    first_ready = next((t["epoch"] for t in times if t["epoch"] >= start and t.get("ready", 0)>1), None)
    first_scale_during_peak = next((t["epoch"] for t in times if t["epoch"] >= peakstart and
                                    t.get("ready",0)==results["peak"]["max_sampled_ready"]),None)
    confirm = recovery(phases["peak"], first_scale_during_peak or peakstart, peakend)
    end = start + duration
    lull = start + results["lull"]["start_s"]
    returned = next((row["epoch"] for row in times if row["epoch"] >= lull and row.get("ready")==row.get("desired")==1),None)
    return {**tested,"validated_gateway_demand":saved["validated_gateway_demand"],"unobserved_at_gateway":missing,
            "max_sample_gap_s":round(max(b["epoch"]-a["epoch"] for a,b in zip(times,times[1:])),2),"phases":results,"maximum_desired":max(r.get("desired",0) for r in times),
            "maximum_ready":max(r.get("ready",0) for r in times),
            "first_desired_above_one_s":round(first_up-start,2) if first_up else None,
            "first_ready_above_one_s":round(first_ready-start,2) if first_ready else None,
            "peak_slo_confirmed_s":round(confirm-peakstart,2) if confirm else None,
            "lull_return_to_floor_s":round(returned-lull,2) if returned else None,
            "desired_replica_seconds":round(integral(times,"desired",start,end),2),
            "ready_replica_seconds":round(integral(times,"ready",start,end),2),
            "approx_worker_cpu_seconds":round(integral(times,"worker_cpu_rate",start,end),2),
            "peak_worker_rss_mib":round(max(r.get("worker_rss_bytes",0) for r in times)/2**20,2),
            "peak_queued_items":max(r.get("queue",0) for r in times),
            "peak_inflight_items":max(r.get("inflight",0) for r in times),
            "peak_queue_age_ms":round(1000*max(r.get("oldest_queue_s",0) for r in times),2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    modes = {path.name:arm(path) for path in args.comparison.iterdir() if path.name in ("fixed","dynamic")}
    assert modes
    if len(modes) == 2:
        for phase in modes["fixed"]["phases"]:
            assert modes["fixed"]["phases"][phase]["offered_rps"] == modes["dynamic"]["phases"][phase]["offered_rps"]
    write_json(args.output,modes)
    for name, result in modes.items():
        print(f"{name}: {result['valid_rate']:.2%} valid, {result['p95_ms']}ms p95; "
              f"{result['ready_replica_seconds']} ready replica-seconds")


if __name__ == "__main__":
    main()
