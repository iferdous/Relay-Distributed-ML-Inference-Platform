"""Run and summarize the unbatched k6 baseline against the Stage 3 Compose stack."""

import argparse
import csv
import gzip
import json
import math
import os
import platform
import subprocess
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
K6 = "benchmarks/k6/sentiment.js"
COUNTERS = {"relay_issued", "dropped_iterations", "relay_timely_predictions", "relay_golden_checks", "relay_golden_mismatches"}
SAMPLES = {"relay_valid_prediction", "relay_client_latency_ms"}


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def capture(*command):
    return subprocess.check_output(command, cwd=ROOT, text=True).strip()


def write_json(path, content):
    path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


def summarize(raw_file, duration, targets):
    counters = Counter()
    samples = defaultdict(list)
    statuses = Counter()
    with gzip.open(raw_file, "rt") as data:
        for line in data:
            event = json.loads(line)
            if event["type"] != "Point":
                continue
            metric, point = event["metric"], event["data"]
            if metric in COUNTERS:
                counters[metric] += int(point["value"])
            elif metric in SAMPLES:
                samples[metric].append(point["value"])
            elif metric == "http_reqs":
                statuses[point.get("tags", {}).get("status", "unknown")] += int(point["value"])

    issued = counters["relay_issued"]
    latency = sorted(samples["relay_client_latency_ms"])
    valid = int(sum(samples["relay_valid_prediction"]))
    timely = counters["relay_timely_predictions"]
    if (issued == 0 or len(latency) != issued or len(samples["relay_valid_prediction"]) != issued
            or sum(statuses.values()) != issued or not 0 <= timely <= valid <= issued
            or counters["relay_golden_checks"] == 0):
        raise RuntimeError(f"Inconsistent client metrics in {raw_file}")
    percentile = {f"p{p}_ms": latency[math.ceil(p * issued / 100) - 1] for p in (50, 95, 99)}
    passes = (
        valid / issued >= targets["success_rate"]
        and percentile["p95_ms"] <= targets["p95_ms"]
        and counters["dropped_iterations"] == 0
        and counters["relay_golden_mismatches"] == 0
    )
    return {
        "duration_s": duration,
        "scheduled_iterations": issued + counters["dropped_iterations"],
        "issued": issued, "valid": valid, "timely": timely,
        "valid_rate": valid / issued, "goodput_per_s": timely / duration,
        "dropped_iterations": counters["dropped_iterations"],
        "golden_checks": counters["relay_golden_checks"],
        "golden_mismatches": counters["relay_golden_mismatches"],
        "status_counts": dict(sorted(statuses.items())), "passes_aggregate_gate": passes,
        **percentile,
    }


def metrics_snapshot(directory, suffix, metrics_urls):
    for name, url in metrics_urls.items():
        with urlopen(url, timeout=3) as response:
            (directory / f"{name}-{suffix}.prom").write_bytes(response.read())


def run_trial(directory, base_env, durations, targets, metrics_urls, rate=None, *, warmup_latency_gate=True):
    directory.mkdir()
    with (directory / "warmup.log").open("w") as stream:
        # Re-warm on the same route outside the measured interval.
        subprocess.run(["k6", "run", "--quiet", K6], cwd=ROOT,
                       env={**base_env, "RELAY_PROFILE": "smoke", "RELAY_CHECK_GOLDENS": "0",
                            "RELAY_WARMUP_ONLY": "0" if warmup_latency_gate else "1"},
                       stdout=stream, stderr=subprocess.STDOUT, check=True)
    env = {**base_env, "RELAY_PROFILE": "trace" if rate is None else "steady", "RELAY_WARMUP_ONLY": "0"}
    duration = durations["trace"] if rate is None else durations["steady"]
    if rate is not None:
        env.update(RELAY_STEADY_RPS=str(rate), RELAY_STEADY_DURATION=f"{duration}s")
    metrics_snapshot(directory, "before", metrics_urls)
    raw = directory / "metrics.json.gz"
    started = now()
    wall_start = time.monotonic()
    with (directory / "k6.log").open("w") as stream:
        result = subprocess.run(["k6", "run", "--quiet", "--out", f"json={raw}", K6], cwd=ROOT,
                                env=env, stdout=stream, stderr=subprocess.STDOUT)
    ended = now()
    elapsed = time.monotonic() - wall_start
    if result.returncode not in (0, 99):
        raise RuntimeError(f"k6 failed with exit {result.returncode}; inspect {directory / 'k6.log'}")
    metrics_snapshot(directory, "after", metrics_urls)
    report = {
        "trial": directory.name, "offered_rps": rate, "started_utc": started,
        "ended_utc": ended, "wall_elapsed_s": round(elapsed, 3),
        "k6_exit_code": result.returncode, **summarize(raw, duration, targets),
    }
    write_json(directory / "summary.json", report)
    print(f"{directory.name}: {report['valid_rate']:.2%} valid, {report['p95_ms']} ms p95, "
          f"{report['goodput_per_s']:.2f} timely/s, {report['dropped_iterations']} drops", flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rates", help="Comma-separated steady offered rates")
    parser.add_argument("--repeat", type=int)
    parser.add_argument("--duration", type=int, default=60, help="Steady trial seconds")
    parser.add_argument("--skip-trace", action="store_true")
    parser.add_argument("--id", default=datetime.now(UTC).strftime("arm64-%Y%m%dT%H%M%SZ"))
    args = parser.parse_args()
    workload = json.loads((ROOT / "benchmarks/workload.json").read_text())
    frozen = workload["baseline"]
    rates = sorted(set(map(int, args.rates.split(",")))) if args.rates else frozen["steady_rates_per_second"]
    if args.repeat is None:
        args.repeat = frozen["steady_trials_per_rate"]
    if not rates or rates[0] < 1 or args.repeat < 1 or args.duration < 1 or not args.id.replace("-", "").isalnum():
        parser.error("Use positive rates, repeats and duration, with an alphanumeric run ID.")
    fixture = json.loads((ROOT / "fixtures/sentiment/manifest.json").read_text())
    trace_seconds = sum(int(stage["duration"].removesuffix("s")) for stage in workload["trace"])
    run = ROOT / ".relay" / "stage3-baseline" / args.id
    run.mkdir(parents=True)
    base = os.environ.get("RELAY_BASE_URL", "http://127.0.0.1:8080")
    metrics_urls = {
        "gateway": os.environ.get("RELAY_GATEWAY_METRICS", "http://127.0.0.1:9090/metrics"),
        "worker": os.environ.get("RELAY_WORKER_METRICS", "http://127.0.0.1:9091/metrics"),
    }
    environment = {**os.environ, "RELAY_BASE_URL": base, "RELAY_EXPECTED_VERSION": "v1", "RELAY_CHECK_GOLDENS": "1"}
    source = capture("git", "rev-parse", "HEAD")
    services = json.loads(capture("docker", "compose", "config", "--format", "json"))["services"]
    images = {}
    for name, service in services.items():
        image = json.loads(capture("docker", "image", "inspect", service["image"]))[0]
        images[name] = {
            "id": image["Id"], "platform": f"{image['Os']}/{image['Architecture']}",
            "cpu_limit": service["cpus"], "memory_limit": service["mem_limit"], "command": service["command"],
        }
    manifest = {
        "run_id": args.id, "source_commit": source, "git_dirty": bool(capture("git", "status", "--porcelain")),
        "started_utc": now(), "host": {"architecture": platform.machine(), "logical_cpus": os.cpu_count(),
        "cpu": capture("sysctl", "-n", "machdep.cpu.brand_string") if platform.system() == "Darwin" else platform.processor()},
        "docker": capture("docker", "info", "--format", "{{.ServerVersion}} {{.OSType}}/{{.Architecture}} cpus={{.NCPU}} mem={{.MemTotal}}"),
        "compose": capture("docker", "compose", "version"), "k6": capture("k6", "version"),
        "policy": {"worker_count": 1, "max_batch": 1, "worker_concurrency": 1, "worker_threads": 2,
                   "gateway_capacity": 8, "application_retries": 0, "warmup": "3-second open-arrival smoke before each trial"},
        "images": images, "artifacts": fixture["artifacts"], "fixtures": fixture["fixture_sha256"],
        "workload": workload, "rates": rates, "trials_per_rate": args.repeat,
        "steady_seconds": args.duration, "trace_seconds": 0 if args.skip_trace else trace_seconds,
        "generator": "single host process outside the Docker VM on the same physical machine",
    }
    write_json(run / "manifest.json", manifest)

    durations = {"steady": args.duration, "trace": trace_seconds}
    results = []
    for repeat in range(1, args.repeat + 1):
        for rate in rates if repeat % 2 else reversed(rates):
            results.append(run_trial(run / f"rate-{rate:03d}-trial-{repeat}", environment,
                                     durations, workload["thresholds"], metrics_urls, rate))
    trace = None
    if not args.skip_trace:
        trace = run_trial(run / "trace", environment, durations, workload["thresholds"], metrics_urls)

    stable = [r for r in rates if all(t["passes_aggregate_gate"] for t in results if t["offered_rps"] == r)]
    missed = [r for r in rates if r not in stable]
    write_json(run / "summary.json", {
        "run_id": args.id, "source_commit": source, "trials": results, "trace": trace,
        "highest_passing_offered_rps": max(stable, default=None),
        "first_missed_offered_rps": min(missed, default=None),
    })
    fields = ("trial", "offered_rps", "issued", "valid_rate", "goodput_per_s", "p50_ms", "p95_ms",
              "p99_ms", "dropped_iterations", "golden_mismatches", "passes_aggregate_gate")
    with (run / "steady.csv").open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    print(run)


if __name__ == "__main__":
    main()
