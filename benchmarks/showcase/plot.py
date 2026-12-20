"""Render the portfolio figures from archived trial tables. Run from any directory."""

import json
import sys
from datetime import datetime
from pathlib import Path
from statistics import mean

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard"))
from evidence import trials

rows = trials()
fig, axes = plt.subplots(2, 3, figsize=(14, 8), layout="constrained")
colors = ["#374151", "#3674b5", "#a34434"]
for key, ax, label in zip(
    ["success", "p95", "goodput"],
    axes[0],
    ["Valid predictions / s", "Client p95 (ms)", "Timely predictions / s"],
):
    for group, profile, color in zip(
        ["Baseline", "Batch comparison", "Batch comparison"],
        ["direct", "single", "sixteen"],
        colors,
    ):
        subset = [r for r in rows if r["group"] == group and r["profile"] == profile]
        rates = sorted({r["offered"] for r in subset})
        samples = [[r[key] for r in subset if r["offered"] == rate] for rate in rates]
        ax.plot(rates, [mean(v) for v in samples], "o-", color=color, label=profile)
        ax.fill_between(
            rates,
            list(map(min, samples)),
            list(map(max, samples)),
            color=color,
            alpha=0.16,
        )
    ax.set(title=label, xlabel="Offered requests / s")
axes[0, 0].legend(frameon=False)
screen = sorted(
    (
        r
        for r in rows
        if r["group"] == "Batch screen"
        and r["offered"] == 30
        and r["profile"] not in ("direct", "four-long")
    ),
    key=lambda r: r["cap"],
)
axes[1, 0].plot(
    [r["cap"] for r in screen], [r["success"] for r in screen], "o-", color=colors[1]
)
axes[1, 0].set(
    title="Valid predictions / s at 30 offered",
    xlabel="Configured batch cap · 8 ms formation",
)
drill = next(
    d
    for d in json.loads((ROOT / "benchmarks/stage5-arm64/drills.json").read_text())
    if d["drill"] == "abrupt"
)
start = datetime.fromisoformat(drill["trigger_utc"])
for i, (key, label) in enumerate(
    [
        ("first_survivor_success_assigned_utc", "Survivor assigned"),
        ("detected_utc", "Loss observed"),
        ("recovery_verified_utc", "Recovery verified"),
        ("warm_replacement_utc", "Replacement warm"),
    ]
):
    elapsed = (datetime.fromisoformat(drill[key]) - start).total_seconds()
    axes[1, 1].barh(label, elapsed, color=colors[1])
    axes[1, 1].text(elapsed + 0.05, i, f"{elapsed:.2f}", va="center", fontsize=9)
axes[1, 1].set(
    title="Abrupt loss with a warm survivor",
    xlabel="Seconds since worker kill",
    xlim=(0, 7),
)
for arm, color in zip(["fixed", "dynamic"], colors[1:]):
    data = json.loads((ROOT / "benchmarks/stage7/comparison.json").read_text())[arm]
    axes[1, 2].plot(
        ["p50", "p95", "p99"],
        [data[k + "_ms"] for k in ("p50", "p95", "p99")],
        "o-",
        label=arm,
        color=color,
    )
axes[1, 2].set(
    title="All-outcome client latency (ms)", xlabel="Matched 208-second scaling trace"
)
axes[1, 2].legend(frameon=False)
for ax in axes.flat:
    ax.grid(axis="y", alpha=0.16)
    ax.spines[["right", "top"]].set_visible(False)
fig.suptitle("Relay  /  CPU inference under load", fontsize=20)
fig.savefig(Path(__file__).with_name("results.png"), dpi=160)
