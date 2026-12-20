"""Normalize frozen trials for the local API and reproducible figures."""

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "benchmarks"


def trials():
    rows = []
    for group, path, seconds in [
        ("Baseline", "stage3-arm64/steady.csv", 60),
        ("Baseline", "stage3-arm64/refinement/steady.csv", 60),
        ("Batch screen", "stage4-arm64/screen/trials.csv", 10),
        ("Batch comparison", "stage4-arm64/formal/trials.csv", 30),
        ("Routing", "stage5-arm64/trials.csv", 15),
    ]:
        manifest = BENCH / path.rsplit("/", 1)[0] / "manifest.json"
        profiles = json.loads(manifest.read_text()).get("profiles", {})
        with (BENCH / path).open() as source:
            for row in csv.DictReader(source):
                profile = row.get("profile", "direct")
                cap, wait = profiles.get(profile, [1, "direct"])
                replicas = 2 if group == "Routing" else 1
                valid = round(int(row["issued"]) * float(row["valid_rate"]))
                rows.append(
                    {
                        "group": group,
                        "profile": row.get("policy", profile),
                        "condition": row.get("condition", "uniform"),
                        "workers": replicas,
                        "cap": 4 if replicas == 2 else max(1, cap),
                        "wait": wait if replicas == 1 else "8ms",
                        "offered": int(row["offered_rps"]),
                        "trial": row.get("trial", row.get("repeat")),
                        "success": valid / seconds,
                        "goodput": float(row["goodput_per_s"]),
                        "valid": 100 * float(row["valid_rate"]),
                        "issued": int(row["issued"]),
                        "p50": float(row["p50_ms"]),
                        "p95": float(row["p95_ms"]),
                        "p99": float(row["p99_ms"]),
                        "batch": float(row["mean_batch_size"])
                        if row.get("mean_batch_size")
                        else None,
                        "rss_mib": int(row["worker_peak_bytes"]) / 2**20
                        if row.get("worker_peak_bytes")
                        else None,
                        "source": path,
                    }
                )
    return rows
