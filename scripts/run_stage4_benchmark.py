"""Screen batch settings and compare one candidate with the same-image size-one control."""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from audit_stage3_baseline import prometheus_counts, prometheus_delta
from run_stage3_baseline import ROOT, capture, run_trial, write_json

COMPOSE = ("docker", "compose", "-f", "compose.yaml", "-f", "compose.stage4.yaml")
PROFILES = {
    "direct": (0, "8ms"),
    "single": (1, "8ms"),
    "four": (4, "8ms"),
    "eight": (8, "8ms"),
    "sixteen": (16, "8ms"),
    "thirtytwo": (32, "8ms"),
    "four-long": (4, "20ms"),
}
SELECTION_RULE = (
    "At the highest screening rate, prefer batched profiles with p95 within the frozen limit, "
    "zero generator drops and no golden mismatches. In that set, select the highest measured "
    "goodput, breaking ties by lower p95 and then smaller maximum batch size. "
    "If none meet the latency limit, select the highest timely goodput among generator-valid profiles."
)


def configure(profile, base):
    size, formation = PROFILES[profile]
    env = {**os.environ, "RELAY_BATCH_SIZE": str(size), "RELAY_BATCH_FORMATION": formation,
           "RELAY_BATCH_QUEUE_WAIT": "180ms", "RELAY_BATCH_LATENCY_TARGET": "250ms",
           "RELAY_BATCH_ITEM_ESTIMATE": "60ms"}
    subprocess.run([*COMPOSE, "up", "-d", "--no-deps", "--no-build", "--force-recreate", "gateway"],
                   cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            with urlopen(base + "/readyz", timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, HTTPError):
            pass
        time.sleep(0.1)
    raise RuntimeError(f"The gateway never became ready for {profile}.")


def histogram(before, after, name):
    def delta(key):
        return after.get(key, 0) - before.get(key, 0)

    count = round(delta(name + "_count"))
    if count == 0:
        return None
    prefix = name + '_bucket{le="'
    cumulative = sorted(
        (float(key[len(prefix):-2]), round(delta(key)))
        for key in after if key.startswith(prefix)
    )
    if not cumulative or cumulative[-1][1] != count:
        raise ValueError(f"Inconsistent histogram {name}")
    nonempty = [(bound, total - (cumulative[index-1][1] if index else 0))
                for index, (bound, total) in enumerate(cumulative)]
    return {
        "count": count, "mean": delta(name + "_sum") / count,
        "p95_upper_bound": next(bound if bound != float("inf") else None
                                for bound, total in cumulative if total >= count * 0.95),
        "nonempty_buckets": {str(bound): items for bound, items in nonempty if items},
    }


def trial_telemetry(directory, trial, profile):
    gateway_before = prometheus_counts(directory / "gateway-before.prom")
    gateway_after = prometheus_counts(directory / "gateway-after.prom")
    worker_before = prometheus_counts(directory / "worker-before.prom")
    worker_after = prometheus_counts(directory / "worker-after.prom")
    report = prometheus_delta(directory)
    if not (report["terminal"] == report["validated"] == trial["issued"]
            and report["overloaded"] == trial["status_counts"].get("429", 0)):
        raise RuntimeError(f"Gateway and client totals disagree in {directory}")
    if gateway_after.get("relay_batcher_queued_items", 0) != 0 or gateway_after.get("relay_batcher_inflight_batches", 0) != 0:
        raise RuntimeError(f"Scheduler accounting did not return to zero in {directory}")
    batches = histogram(gateway_before, gateway_after, "relay_batcher_batch_size")
    executed = histogram(worker_before, worker_after, "relay_worker_batch_size")
    budget_key = "relay_batcher_budget_limited_dispatches_total"
    budget_limited = round(gateway_after.get(budget_key, 0) - gateway_before.get(budget_key, 0))
    if profile != "direct" and batches is None:
        raise RuntimeError(f"No batch metrics in {directory}")
    resources = capture(*COMPOSE, "exec", "-T", "worker", "cat", "/sys/fs/cgroup/memory.peak", "/sys/fs/cgroup/memory.max")
    peak, limit = map(int, resources.splitlines())
    if peak > limit:
        raise RuntimeError(f"Worker cgroup memory limit exceeded in {directory}")
    return {
        "gateway": report,
        "dispatched_batch_sizes": batches,
        "budget_limited_dispatches": budget_limited,
        "executed_batch_sizes": executed,
        "formation_wait_s": histogram(gateway_before, gateway_after, "relay_batcher_formation_seconds"),
        "capacity_wait_s": histogram(gateway_before, gateway_after, "relay_batcher_capacity_wait_seconds"),
        "worker_rpc_s": histogram(gateway_before, gateway_after, "relay_gateway_worker_rpc_duration_seconds"),
        "worker_cgroup_peak_bytes": peak, "worker_cgroup_limit_bytes": limit,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("screen", "formal"))
    parser.add_argument("--id", required=True)
    parser.add_argument("--candidate", choices=list(PROFILES)[2:])
    parser.add_argument("--resume", action="store_true", help="Reuse completed trials with an identical runtime and plan.")
    args = parser.parse_args()
    if not args.id.replace("-", "").isalnum() or args.phase == "formal" and not args.candidate:
        parser.error("Use an alphanumeric run ID and specify the formal candidate.")
    destination = ROOT / ".relay" / "stage4-benchmark" / args.id
    destination.mkdir(parents=True, exist_ok=args.resume)
    frozen = json.loads((ROOT / "benchmarks/stage3-arm64/manifest.json").read_text())
    workload = json.loads((ROOT / "benchmarks/workload.json").read_text())
    fixture = json.loads((ROOT / "fixtures/sentiment/manifest.json").read_text())
    if workload != frozen["workload"] or fixture["fixture_sha256"] != frozen["fixtures"] or fixture["artifacts"] != frozen["artifacts"]:
        raise RuntimeError("The frozen workload, fixtures or artifact digests changed.")

    compose = json.loads(capture(*COMPOSE, "config", "--format", "json"))["services"]
    images = {}
    for name, service in compose.items():
        image = json.loads(capture("docker", "image", "inspect", service["image"]))[0]
        reference = frozen["images"][name]
        if (service["cpus"], service["mem_limit"], f"{image['Os']}/{image['Architecture']}") != (
            reference["cpu_limit"], reference["memory_limit"], reference["platform"],
        ):
            raise RuntimeError(f"{name} resources differ from the frozen baseline.")
        images[name] = {"id": image["Id"], "cpu_limit": service["cpus"], "memory_limit": service["mem_limit"]}
    screen = args.phase == "screen"
    profiles = list(PROFILES) if screen else ["single", args.candidate]
    rates = [15, 30] if screen else [2, 8, 15, 30]
    duration = 10 if screen else 30
    repeats = 1 if screen else 2
    metadata = {
        "run_id": args.id, "phase": args.phase, "source_commit": capture("git", "rev-parse", "HEAD"),
        "git_dirty": bool(capture("git", "status", "--porcelain")), "frozen_stage3_source": frozen["source_commit"],
        "images": images, "k6": capture("k6", "version"), "docker": capture("docker", "version", "--format", "{{.Server.Version}}"),
        "profiles": {name: list(PROFILES[name]) for name in profiles}, "offered_rates": rates,
        "steady_seconds": duration, "repeats": repeats, "queue_wait": "180ms", "worker_slots": 1,
        "selection_rule": SELECTION_RULE, "soft_latency_target_ms": 250, "estimated_ms_per_item": 60, "workload": workload, "artifact_sha256": fixture["artifacts"],
        "fixture_sha256": fixture["fixture_sha256"],
    }
    manifest_path = destination / "manifest.json"
    if args.resume and manifest_path.exists():
        original = json.loads(manifest_path.read_text())
        keys = set(metadata) - {"source_commit", "git_dirty"}
        changed = sorted(key for key in keys if original[key] != metadata[key])
        if changed or original["git_dirty"] or metadata["git_dirty"]:
            raise RuntimeError(f"Cannot resume on a changed or dirty experiment: {', '.join(changed)}")
        original["resumed_at_source_commit"] = metadata["source_commit"]
        write_json(manifest_path, original)
    else:
        write_json(manifest_path, metadata)

    base = os.environ.get("RELAY_BASE_URL", "http://127.0.0.1:8080")
    base_env = {**os.environ, "RELAY_BASE_URL": base, "RELAY_EXPECTED_VERSION": "v1", "RELAY_CHECK_GOLDENS": "1"}
    metric_urls = {
        "gateway": os.environ.get("RELAY_GATEWAY_METRICS", "http://127.0.0.1:9090/metrics"),
        "worker": os.environ.get("RELAY_WORKER_METRICS", "http://127.0.0.1:9091/metrics"),
    }
    all_trials = []
    for repeat in range(1, repeats + 1):
        for profile in profiles if repeat % 2 else reversed(profiles):
            configured = False
            for rate in rates if repeat % 2 else reversed(rates):
                directory = destination / f"{profile}-rate-{rate:03d}-trial-{repeat}"
                prior = directory / "summary.json"
                if args.resume and prior.exists():
                    previous = json.loads(prior.read_text())
                    if "telemetry" in previous:
                        all_trials.append(previous)
                        print(f"Reusing completed trial {directory.name}.", flush=True)
                        continue
                if args.resume and directory.exists():
                    partials = destination / ".partial"
                    partials.mkdir(exist_ok=True)
                    directory.rename(partials / f"{directory.name}-{time.time_ns()}")
                if not configured:
                    configure(profile, base)
                    configured = True
                report = run_trial(directory, base_env, {"steady": duration}, workload["thresholds"], metric_urls, rate,
                                   warmup_latency_gate=False)
                telemetry = trial_telemetry(directory, report, profile)
                trial = {"profile": profile, **report, "telemetry": telemetry}
                write_json(directory / "summary.json", trial)
                all_trials.append(trial)

    selection = None
    if screen:
        valid = [t for t in all_trials if t["profile"] not in ("direct", "single") and
                 t["offered_rps"] == max(rates) and not t["dropped_iterations"] and not t["golden_mismatches"]]
        in_budget = [t for t in valid if t["p95_ms"] <= workload["thresholds"]["p95_ms"]]
        winner = max(in_budget or valid, key=lambda t: (
            t["goodput_per_s"], -t["p95_ms"], -PROFILES[t["profile"]][0],
        ))
        selection = {"profile": winner["profile"], "within_p95_limit": bool(in_budget), "trial": winner["trial"]}
    write_json(destination / "summary.json", {"run_id": args.id, "candidate_selection": selection, "trials": all_trials})
    print(f"{destination}\nSelection: {selection}", flush=True)


if __name__ == "__main__":
    main()
