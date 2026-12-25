"""Render the Stage 10 report figures from the local reanalysis and raw archive."""

import argparse
import gzip
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from audit_stage7 import percentile, seconds
from stage10_reliability import count

PALETTE = {"fixed": "#315d8b", "dynamic": "#008773"}
LABELS = {"fixed": "Fixed four", "dynamic": "HPA one to four"}
PHASES = {
    "quiet": "Quiet",
    "brief": "2 s burst",
    "gap": "Gap",
    "peak": "Peak",
    "lull": "Lull",
}
STYLES = {"quiet": "o", "brief": "D", "gap": "x", "peak": "s", "lull": "^"}


def read(path):
    return json.loads(path.read_text())


def style(axes):
    for ax in axes:
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", alpha=0.20)
        ax.set_axisbelow(True)


def performance(report, destination):
    fig, axes = plt.subplots(1, 2, figsize=(11.8, 4.6), layout="constrained")
    for ax, key, y in zip(
        axes,
        ("goodput_per_s", "p95_ms"),
        ("Timely predictions / s", "Client p95 · ms"),
        strict=True,
    ):
        for mode, color in PALETTE.items():
            names = list(report["pairs"][0]["arms"][mode]["phases"])
            for index, phase in enumerate(names):
                rows = [p["arms"][mode]["phases"][phase] for p in report["pairs"]]
                values = [row[key] for row in rows]
                middle = median(values)
                x = rows[0]["offered_rps"]
                ax.errorbar(
                    x + (-0.20 if mode == "fixed" else 0.20) + (index == 2) * 0.07,
                    middle,
                    yerr=[[middle - min(values)], [max(values) - middle]],
                    fmt=STYLES[phase],
                    color=color,
                    capsize=4,
                    ms=7,
                    label=LABELS[mode] if index == 0 else None,
                )
                if mode == "dynamic" and phase in ("peak", "brief"):
                    ax.annotate(
                        PHASES[phase],
                        (x + 0.3, middle),
                        xytext=(0, 10),
                        textcoords="offset points",
                        ha="center",
                        fontsize=8,
                    )
        ax.set(
            xlabel="Offered requests / second",
            ylabel=y,
            xticks=[2, 3, 24, 28],
            xlim=(0.8, 30),
        )
        if key == "p95_ms":
            ax.axhline(
                250, color="#884624", ls="--", alpha=0.70, label="250 ms objective"
            )
        ax.legend(frameon=False, loc="best")
    style(axes)
    fig.suptitle("Relay · Paired serving outcomes by traffic phase", fontsize=17)
    fig.savefig(destination / "performance.png", dpi=175)
    plt.close(fig)


def client_points(raw, start, step):
    codes = Counter()
    latency = {}
    with gzip.open(raw, "rt") as source:
        for line in source:
            e = json.loads(line)
            if e["type"] != "Point":
                continue
            item = e["data"]
            bucket = int((seconds(item["time"]) - start) // step) * step
            if e["metric"] == "http_reqs" and item["tags"].get("status") != "200":
                codes[bucket] += 1
            if e["metric"] == "relay_client_latency_ms":
                latency.setdefault(bucket, []).append(item["value"])
    return codes, latency


def incident(report, raw, destination):
    fig, axes = plt.subplots(
        3, 2, figsize=(12, 7.1), sharex="col", layout="constrained"
    )
    for c, (name, label) in enumerate(
        [
            ("worker_kill", "Abrupt worker loss"),
            ("gateway_restart", "Gateway replacement"),
        ]
    ):
        run = report["reliability"][name]
        directory = raw / "reliability" / name
        start = run["start_epoch"]
        failed, latency = client_points(directory / "metrics.json.gz", start, 2)
        ticks = list(range(0, run["duration_s"], 2))
        axes[0, c].set(title=label, ylabel="Non-200s / 2 s")
        axes[0, c].bar(
            ticks,
            [failed.get(t, 0) for t in ticks],
            width=1.5,
            align="edge",
            color="#a04330",
        )
        axes[0, c].set_ylim(0, max(1, max(failed.values(), default=0)) + 1)
        axes[1, c].set(ylabel="Client p95 · ms")
        axes[1, c].plot(
            ticks,
            [percentile(latency.get(t, []), 0.95) for t in ticks],
            ".-",
            color="#315d8b",
        )
        axes[1, c].axhline(250, color="#884624", ls="--", alpha=0.65)
        pods = [p for p in read(directory / "pods.json") if "pods" in p]
        for role, color in [("worker", "#008773"), ("gateway", "#315d8b")]:
            axes[2, c].step(
                [p["time"] - start for p in pods],
                [count(p["pods"], role) for p in pods],
                where="post",
                label=role,
                color=color,
                linewidth=2,
            )
        axes[2, c].set(
            xlabel="Seconds since first issued request",
            ylabel="Ready pods",
            ylim=(-0.1, 2.3),
            yticks=[0, 1, 2],
        )
        axes[2, c].legend(frameon=False, loc="lower right")
        for ax in axes[:, c]:
            ax.axvline(run["trigger_elapsed_s"], color="#884624", ls=":", linewidth=2)
            recovery = run["sampled_recovery_s"]
            if recovery is not None:
                ax.axvline(
                    run["trigger_elapsed_s"] + recovery,
                    color="#008773",
                    ls=":",
                    linewidth=1.5,
                )
            ax.set_xlim(0, run["duration_s"])
    style(axes.flat)
    fig.suptitle("Relay · Serving sentiment/v1 during controlled failure", fontsize=17)
    fig.supxlabel(
        "Brown dotted line = intervention    Green dotted line = two healthy windows confirmed",
        fontsize=9,
    )
    fig.savefig(destination / "recovery.png", dpi=175)
    plt.close(fig)


def cost(report, destination):
    fig, axes = plt.subplots(
        1, 2, figsize=(10.4, 4.4), layout="constrained", sharey=False
    )
    for ax, key, title in zip(
        axes,
        ("whole_node_usd_per_million", "allocated_workers_usd_per_million"),
        ("One fixed node", "Worker capacity only"),
        strict=True,
    ):
        for i, (mode, color) in enumerate(PALETTE.items()):
            vals = [p["arms"][mode]["trial"][key] for p in report["pairs"]]
            if any(v is None for v in vals):
                continue
            average = median(vals)
            ax.bar(i, average, color=color, alpha=0.20, width=0.56)
            ax.scatter([i - 0.1, i, i + 0.1], vals, color=color, zorder=3)
            ax.text(i, average * 0.5, f"${average:.2f}", ha="center", color="#18242b")
        ax.set(
            title=title,
            ylabel="Modeled USD / million timely predictions",
            xticks=[0, 1],
            xticklabels=list(LABELS.values()),
        )
    style(axes)
    fig.suptitle("Relay · Two cost bases, three paired repeats", fontsize=17)
    fig.savefig(destination / "cost.png", dpi=175)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument(
        "--published", type=Path, default=Path(__file__).resolve().parent
    )
    args = parser.parse_args()
    report = read(args.published / "summary.json")
    performance(report, args.published)
    incident(report, args.raw, args.published)
    cost(report, args.published)


if __name__ == "__main__":
    main()
