"""Plot the Stage 4 controls and selected policy from committed benchmark summaries."""

import argparse
import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def bounds(trials, field, rates, scale):
    points, bottom, top = [], [], []
    for rate in rates:
        samples = [trial[field] * scale for trial in trials if trial["offered_rps"] == rate]
        middle = median(samples)
        points.append(middle)
        bottom.append(middle - min(samples))
        top.append(max(samples) - middle)
    return points, [bottom, top]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage3", type=Path)
    parser.add_argument("stage4", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    baseline = json.loads(args.stage3.read_text())["trials"]
    target = json.loads((args.stage4 / "formal/summary.json").read_text())["trials"]
    candidate = json.loads((args.stage4 / "screen/summary.json").read_text())["candidate_selection"]["profile"]
    rates = sorted({t["offered_rps"] for t in target})
    groups = (
        ("Frozen Stage 3 direct", baseline, "#4b5563", "--", "o"),
        ("Stage 4 queue, max 1", [t for t in target if t["profile"] == "single"], "#17677f", "-", "s"),
        ("Stage 4 " + candidate + " preset", [t for t in target if t["profile"] == candidate], "#a04418", "-", "D"),
    )
    panels = (
        ("goodput_per_s", 1, "Timely predictions/s", None),
        ("p95_ms", 1, "Client p95 (ms)", 250),
        ("valid_rate", 100, "Valid responses (%)", 99),
    )

    fig, axes = plt.subplots(1, 3, figsize=(11.5, 3.9), layout="constrained")
    fig.suptitle("Relay Stage 4  |  Unbatched controls vs. dynamic batching", fontweight="bold")
    for ax, (field, scale, label, threshold) in zip(axes, panels, strict=True):
        for name, trials, color, style, marker in groups:
            middle, error = bounds(trials, field, rates, scale)
            ax.errorbar(rates, middle, yerr=error, color=color, marker=marker, linestyle=style,
                        capsize=3, label=name)
        if threshold is not None:
            ax.axhline(threshold, color="#71717a", linewidth=0.8, linestyle=":")
        ax.set(xlabel="Offered requests/s", ylabel=label, xticks=rates, ylim=(0, None))
        if field == "valid_rate":
            ax.set_ylim(0, 105)
        ax.grid(axis="y", color="#e5e7eb")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=3, frameon=False, fontsize=9)
    fig.savefig(args.output, dpi=160, facecolor="white", metadata={"Software": "Relay benchmark plot"})


if __name__ == "__main__":
    main()
