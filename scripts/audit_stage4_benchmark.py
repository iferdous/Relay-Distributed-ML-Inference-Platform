"""Audit the batching comparison and export its compact reproducibility bundle."""

import argparse
import csv
import gzip
import hashlib
import json
import tarfile
from collections import Counter
from pathlib import Path

from audit_stage3_baseline import prometheus_counts, prometheus_delta
from run_stage3_baseline import summarize, write_json
from run_stage4_benchmark import histogram


def audit(run, phase, output):
    manifest = json.loads((run / "manifest.json").read_text())
    summary = json.loads((run / "summary.json").read_text())
    assert manifest["phase"] == phase and not manifest["git_dirty"], manifest["source_commit"]
    expected = {(name, rate): manifest["repeats"] for name in manifest["profiles"] for rate in manifest["offered_rates"]}
    assert Counter((trial["profile"], trial["offered_rps"]) for trial in summary["trials"]) == expected
    target = output / phase
    target.mkdir(parents=True, exist_ok=True)
    checksums = []
    for trial in summary["trials"]:
        directory = run / trial["trial"]
        raw = directory / "metrics.json.gz"
        derived = summarize(raw, manifest["steady_seconds"], manifest["workload"]["thresholds"])
        assert all(trial[key] == value for key, value in derived.items()), trial["trial"]
        assert derived["dropped_iterations"] == derived["golden_mismatches"] == 0, trial["trial"]
        assert prometheus_delta(directory) == trial["telemetry"]["gateway"], trial["trial"]
        telemetry = trial["telemetry"]
        assert telemetry["worker_cgroup_peak_bytes"] <= telemetry["worker_cgroup_limit_bytes"], trial["trial"]
        gateway = [prometheus_counts(directory / f"gateway-{suffix}.prom") for suffix in ("before", "after")]
        worker = [prometheus_counts(directory / f"worker-{suffix}.prom") for suffix in ("before", "after")]
        assert histogram(*gateway, "relay_batcher_batch_size") == telemetry["dispatched_batch_sizes"], trial["trial"]
        assert histogram(*worker, "relay_worker_batch_size") == telemetry["executed_batch_sizes"], trial["trial"]
        assert histogram(*gateway, "relay_batcher_formation_seconds") == telemetry["formation_wait_s"], trial["trial"]
        assert histogram(*gateway, "relay_batcher_capacity_wait_seconds") == telemetry["capacity_wait_s"], trial["trial"]
        assert histogram(*gateway, "relay_gateway_worker_rpc_duration_seconds") == telemetry["worker_rpc_s"], trial["trial"]
        cap = manifest["profiles"][trial["profile"]][0]
        sizes = telemetry["executed_batch_sizes"]
        assert sizes and 1 <= sizes["mean"] <= max(cap, 1), trial["trial"]
        with raw.open("rb") as stream:
            checksums.append(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {trial['trial']}/metrics.json.gz")

    write_json(target / "manifest.json", manifest)
    write_json(target / "summary.json", summary)
    (target / "raw-sha256.txt").write_text("\n".join(checksums) + "\n")
    fields = ("trial", "profile", "offered_rps", "issued", "valid_rate", "goodput_per_s", "p50_ms", "p95_ms",
              "p99_ms", "dropped_iterations", "passes_aggregate_gate", "mean_batch_size",
              "formation_p95_upper_s", "capacity_wait_p95_upper_s", "budget_limited_dispatches", "worker_peak_bytes")
    with (target / "trials.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for trial in summary["trials"]:
            metrics = trial["telemetry"]
            writer.writerow({
                **trial, "mean_batch_size": metrics["executed_batch_sizes"]["mean"],
                "formation_p95_upper_s": (metrics["formation_wait_s"] or {}).get("p95_upper_bound"),
                "capacity_wait_p95_upper_s": (metrics["capacity_wait_s"] or {}).get("p95_upper_bound"),
                "budget_limited_dispatches": metrics["budget_limited_dispatches"],
                "worker_peak_bytes": metrics["worker_cgroup_peak_bytes"],
            })
    return manifest, summary


def archive_runs(runs, output):
    retain = {"manifest.json", "summary.json", "metrics.json.gz", "gateway-before.prom", "gateway-after.prom",
              "worker-before.prom", "worker-after.prom", "k6.log", "warmup.log"}
    archive_path = output / "raw-evidence.tar.gz"
    with archive_path.open("wb") as stream, gzip.GzipFile(fileobj=stream, filename="", mode="wb", mtime=0) as zipped:
        with tarfile.open(fileobj=zipped, mode="w|") as archive:
            for phase, run in runs.items():
                for path in sorted(run.rglob("*")):
                    if path.is_file() and path.name in retain and ".partial" not in path.relative_to(run).parts:
                        info = tarfile.TarInfo(f"{phase}/{path.relative_to(run)}")
                        info.size = path.stat().st_size
                        info.mode = 0o644
                        with path.open("rb") as data:
                            archive.addfile(info, data)
    with tarfile.open(archive_path, "r:gz") as archive:
        for phase in runs:
            for line in (output / phase / "raw-sha256.txt").read_text().splitlines():
                expected, path = line.split("  ", 1)
                data = archive.extractfile(f"{phase}/{path}")
                assert data is not None and hashlib.sha256(data.read()).hexdigest() == expected, path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("screen", type=Path)
    parser.add_argument("formal", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--no-archive", action="store_true")
    args = parser.parse_args()
    runs = {"screen": args.screen, "formal": args.formal}
    screen, screening = audit(args.screen, "screen", args.output)
    formal, tests = audit(args.formal, "formal", args.output)
    for key in ("frozen_stage3_source", "workload", "images", "fixture_sha256", "artifact_sha256",
                "estimated_ms_per_item", "soft_latency_target_ms", "queue_wait"):
        assert screen[key] == formal[key], key
    assert set(formal["profiles"]) == {"single", screening["candidate_selection"]["profile"]}
    assert len(tests["trials"]) == 16
    if not args.no_archive:
        archive_runs(runs, args.output)
    print(f"Audited {len(screening['trials'])} screening and {len(tests['trials'])} repeated trials.")


if __name__ == "__main__":
    main()
