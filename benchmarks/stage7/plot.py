"""Render the measured Stage 7 traffic and capacity timeline from the raw archive."""

import argparse
from collections import defaultdict
from datetime import datetime
import gzip
import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

WINDOW = 5


def timestamp(value):
    return datetime.fromisoformat(value).timestamp()


def read_arm(path):
    summary = json.loads((path / "summary.json").read_text())
    elapsed = summary["duration_s"]
    start, points = None, []
    with gzip.open(path / "metrics.json.gz", "rt") as source:
        for line in source:
            event = json.loads(line)
            metric = event["metric"]
            if event["type"] != "Point" or metric not in {
                "relay_issued", "relay_timely_predictions", "relay_client_latency_ms"
            }:
                continue
            row = event["data"]
            when = timestamp(row["time"])
            if start is None and metric == "relay_issued":
                start = when
            if metric != "relay_issued":
                points.append((when, metric, row["value"]))
    assert start is not None
    end = math.ceil(elapsed / WINDOW)
    timely, latencies = defaultdict(float), defaultdict(list)
    for when, metric, value in points:
        bucket = math.floor((when - start) / WINDOW)
        if 0 <= bucket < end:
            if metric == "relay_timely_predictions":
                timely[bucket] += value
            else:
                latencies[bucket].append(value)
    edges = [min(elapsed, i * WINDOW) for i in range(end + 1)]
    buckets = [(a + b) / 2 for a, b in zip(edges, edges[1:])]
    goodput = [timely[i] / (edges[i + 1] - edges[i]) for i in range(end)]
    tail = [sorted(latencies[i])[math.ceil(.95 * len(latencies[i])) - 1] if latencies[i] else math.nan
            for i in range(end)]
    snapshots = [json.loads(line) for line in (path / "timeline.jsonl").read_text().splitlines()]
    snapshots = [row for row in snapshots if "ready" in row and "desired" in row]
    capacity_time = [timestamp(row["time"]) - start for row in snapshots]
    return summary["phases"], buckets, goodput, tail, capacity_time, snapshots


def render(root, output):
    fig, (traffic, replicas, latency) = plt.subplots(3, 1, figsize=(10.8, 7.4), sharex=True,
                                                   layout="constrained")
    fig.suptitle("Relay worker autoscaling under matched traffic", fontsize=17, fontweight="bold")
    palette = ("#55566b", "#007a71")
    for arm, name, color in zip(("fixed", "dynamic"), ("Fixed 4", "Autoscaled"), palette, strict=True):
        phases, bins, timely, p95, timeline, snapshots = read_arm(root / arm)
        traffic.plot(bins, timely, color=color, linewidth=1.9, label=f"{name} timely")
        latency.plot(bins, p95, color=color, linewidth=1.65, label=name)
        replicas.step(timeline, [row["ready"] for row in snapshots], where="post",
                      color=color, linewidth=1.9, label=f"{name} ready")
        if arm == "dynamic":
            replicas.step(timeline, [row["desired"] for row in snapshots], where="post",
                          color="#ad5a22", linewidth=1.4, linestyle="--", label="Autoscaled desired")
    offset, edges, rates = 0, [0], []
    for phase in phases:
        rates.append(phase["rate"])
        end = offset + phase["seconds"]
        edges.append(end)
        if phase["phase"] in {"brief", "peak"}:
            for ax in (traffic, replicas, latency):
                ax.axvspan(offset, end, color="#e6eef1", alpha=.7, linewidth=0)
        offset = end
    traffic.stairs(rates, edges, color="#202d38", linestyle=":", linewidth=1.7, label="Offered")
    latency.axhline(250, color="#ad5a22", linestyle="--", linewidth=1.2, label="250 ms target")
    traffic.set(ylabel="Requests / second", ylim=(0, 31))
    replicas.set(ylabel="Worker replicas", ylim=(0, 4.55), yticks=[0, 1, 2, 3, 4])
    latency.set(ylabel="Client p95 (ms)", xlabel="Seconds after each run began", ylim=(0, None), xlim=(0, offset))
    for ax in (traffic, replicas, latency):
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="#e5e7eb", linewidth=.7)
        ax.legend(loc="upper right", frameon=False, ncols=3, fontsize=8.5)
    fig.savefig(output, dpi=160, facecolor="white", metadata={"Software":"Relay benchmark plot"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    render(args.comparison,args.output)
