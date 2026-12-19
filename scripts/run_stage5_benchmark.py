"""Repeat equal-load routing comparisons using the frozen Stage 3 k6 workload."""

import argparse
import hashlib
import itertools
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

from run_stage3_baseline import ROOT, capture, run_trial, write_json

COMPOSE = ["docker", "compose", "-f", "compose.stage5.yaml"]


def compose(env, *args):
    return subprocess.run([*COMPOSE, *args], cwd=ROOT, env=env, check=True)


def read_metrics(url):
    with urlopen(url, timeout=2) as response:
        return response.read().decode()


def await_ready(url, names, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            metrics = read_metrics(url)
        except OSError:
            metrics = ""
        if all(f'relay_route_worker_state{{state="ready",worker="{name}"}} 1' in metrics for name in names):
            return
        time.sleep(0.1)
    raise RuntimeError(f"Replicas did not become ready: {names}")


def endpoints(env):
    api = "http://127.0.0.1:" + env.get("RELAY_HTTP_PORT", "18080")
    metrics = {
        "gateway": (env.get("RELAY_GATEWAY_METRICS_PORT", "19090")),
        "worker-a": (env.get("RELAY_WORKER_A_METRICS_PORT", "19091")),
        "worker-b": (env.get("RELAY_WORKER_B_METRICS_PORT", "19092")),
    }
    return api, {name: f"http://127.0.0.1:{port}/metrics" for name, port in metrics.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rates", type=int, nargs="+", default=[8, 36])
    parser.add_argument("--duration", type=int, default=15)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--slow-ms", type=int, default=100)
    args = parser.parse_args()
    if min(*args.rates, args.duration, args.repeat, args.slow_ms) < 1 or args.slow_ms > 1000:
        parser.error("rates, durations, repeats and delay must be positive, with slow-ms at most 1000")
    output = args.output.resolve()
    output.mkdir(parents=True)
    api, metrics = endpoints(os.environ)
    env = {**os.environ, "RELAY_BASE_URL": api, "RELAY_CHECK_GOLDENS": "1", "RELAY_EXPECTED_VERSION": "v1",
           "RELAY_BATCH_SIZE": "4", "RELAY_ROUTING_LOG_ATTEMPTS": "false"}
    workload = json.loads((ROOT / "benchmarks/workload.json").read_text())
    inputs = ["benchmarks/workload.json", "benchmarks/k6/sentiment.js", "fixtures/sentiment/replay.json",
              "fixtures/sentiment/manifest.json", "fixtures/sentiment/contract-cases.json", "compose.stage5.yaml",
              "scripts/stage5_slow_worker.py"]
    conditions = list(itertools.product(("uniform", "slow-b"), ("round-robin", "least-outstanding")))
    write_json(output / "manifest.json", {
        "git_head_at_measurement": capture("git", "rev-parse", "HEAD"),
        "k6": capture("k6", "version"),
        "docker": capture("docker", "version", "--format", "{{.Server.Version}}"),
        "docker_vm": capture("docker", "info", "--format", "{{.Architecture}} {{.NCPU}} CPUs {{.MemTotal}} bytes"),
        "images": {name: capture("docker", "image", "inspect", "--format", "{{.Id}}", f"relay-{name}:stage5")
                   for name in ("worker", "gateway")},
        "rates": args.rates, "duration_s": args.duration, "repeats": args.repeat, "delay_ms": args.slow_ms,
        "batch_cap": 4, "gateway_batch_slots": 4, "worker_slots_each": 2, "onnx_threads_each": 2,
        "worker_cpu_each": 2, "worker_memory_mib_each": 1536, "gateway_cpu": .5, "gateway_memory_mib": 128,
        "gate": workload["thresholds"],
        "inputs_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in inputs},
    })
    for repetition in range(1, args.repeat + 1):
        order = conditions if repetition % 2 else conditions[::-1]
        rates = args.rates if repetition % 2 else args.rates[::-1]
        for condition, policy in order:
            deployment = {**env, "RELAY_ROUTING_POLICY": policy,
                          "RELAY_SLOW_MS": str(args.slow_ms if condition == "slow-b" else 0)}
            compose(deployment, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "60")
            await_ready(metrics["gateway"], ("worker-a", "worker-b"))
            for rate in rates:
                name = f"repeat-{repetition}_{condition}_{policy}_{rate}rps"
                run_trial(output / name, env, {"steady": args.duration}, workload["thresholds"],
                          metrics, rate, warmup_latency_gate=False)


if __name__ == "__main__":
    main()
