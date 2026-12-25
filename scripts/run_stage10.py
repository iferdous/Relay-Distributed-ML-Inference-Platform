"""Run the predeclared Stage 10 capacity comparison in the dedicated kind lab."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from run_stage3_baseline import ROOT, write_json
from run_stage7 import (
    SIGNALS,
    deployment,
    gateway_metrics,
    make_env,
    monitoring,
    ready_at,
    run_trace,
    scalar,
    set_dynamic,
    set_fixed,
)
from stage6_e2e import eventually, forward, kube, operator

PLAN = ROOT / "benchmarks/stage10/experiment.json"
POLICY = ROOT / "deploy/stage7/scaledobject.yaml"
BATCH_RATE = 'sum(rate(relay_batcher_batch_size_count{job="relay-gateways"}[16s]))'
SIGNALS["mean_batch_size"] = (
    'sum(rate(relay_batcher_batch_size_sum{job="relay-gateways"}[16s]))'
    f" / ({BATCH_RATE} > 0)"
)


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def image_and_runtime(deploy):
    obj = json.loads(kube("get", "deploy/" + deploy, "-o", "json"))
    container = obj["spec"]["template"]["spec"]["containers"][0]
    pods = json.loads(
        kube(
            "get",
            "pods",
            "-l",
            ",".join(
                f"{key}={value}"
                for key, value in obj["spec"]["selector"]["matchLabels"].items()
            ),
            "-o",
            "json",
        )
    )["items"]
    image_ids = sorted(
        {
            c.get("imageID", "")
            for p in pods
            if not p["metadata"].get("deletionTimestamp")
            and p["status"].get("phase") == "Running"
            for c in p["status"].get("containerStatuses", [])
            if c.get("imageID")
        }
    )
    return {
        "image": container["image"],
        "image_ids": image_ids,
        "resources": container.get("resources"),
        "args": container.get("args"),
        "initial_replicas": obj["spec"]["replicas"],
    }


def provenance():
    node = json.loads(kube("get", "nodes", "-o", "json"))["items"]
    if len(node) != 1 or node[0]["metadata"]["name"] != "relay-stage6-control-plane":
        raise RuntimeError("Stage 10 uses the dedicated one-node Relay kind lab")
    routes = operator("routes")
    assert {row["model"]: row["version"] for row in routes} == {
        "sentiment": "v1",
        "embedding": "v1",
    }
    fixture = json.loads((ROOT / "fixtures/sentiment/manifest.json").read_text())
    inputs = [
        PLAN,
        POLICY,
        ROOT / "benchmarks/workload.json",
        ROOT / "benchmarks/k6/sentiment.js",
        ROOT / "benchmarks/k6/stage7.js",
        ROOT / "fixtures/sentiment/replay.json",
    ]
    return {
        "source_commit": command("git", "rev-parse", "HEAD"),
        "git_dirty": bool(command("git", "status", "--porcelain")),
        "recorded_at": datetime.now(UTC).isoformat(),
        "host": {
            "arch": platform.machine(),
            "os": platform.platform(),
            "logical_cpus": os.cpu_count(),
            "gpu_execution": False,
            "cpu": command("sysctl", "-n", "machdep.cpu.brand_string")
            if platform.system() == "Darwin"
            else platform.processor(),
            "memory_bytes": int(command("sysctl", "-n", "hw.memsize"))
            if platform.system() == "Darwin"
            else None,
        },
        "docker": command(
            "docker",
            "info",
            "--format",
            "{{.ServerVersion}} {{.OSType}}/{{.Architecture}} {{.NCPU}} CPUs {{.MemTotal}} bytes",
        ),
        "kubernetes": json.loads(kube("version", "-o", "json"))["serverVersion"][
            "gitVersion"
        ],
        "allocatable": node[0]["status"]["allocatable"],
        "generator": command("k6", "version"),
        "generator_placement": "native host; two loopback per-pod forwards",
        "stable_routes": routes,
        "model_bundle": operator("status", "--model", "sentiment")["digest"],
        "sentiment_artifacts": fixture["artifacts"],
        "model_source": fixture["source"],
        "runtime": fixture["runtime"],
        "fixture_seed": fixture["replay"]["order_seed"],
        "inputs_sha256": {
            str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in inputs
        },
        "deployments": {
            name: image_and_runtime(name)
            for name in (
                "relay-gateway",
                "relay-sentiment-v1",
                "relay-embedding-v1",
                "relay-prometheus",
            )
        },
    }


def comparison(out):
    if command("git", "status", "--porcelain"):
        raise RuntimeError("benchmark from a clean checkout")
    out.mkdir(parents=True, exist_ok=False)
    # Store the kind version and baseline image identities before measuring.
    write_json(out / "manifest.json", provenance())
    plan = json.loads(PLAN.read_text())
    with monitoring(out), forward(out) as addresses:
        env, metrics = make_env(addresses), gateway_metrics(addresses)
        try:
            for pair, order in enumerate(plan["orders"], 1):
                folder = out / f"pair-{pair}"
                folder.mkdir()
                for mode in order:
                    if mode == "fixed":
                        set_fixed(4)
                    else:
                        set_dynamic(POLICY)
                    expected = 4 if mode == "fixed" else 1
                    eventually(
                        lambda expected=expected: ready_at(expected),
                        f"{mode} initial capacity unavailable",
                        seconds=120,
                    )
                    with (folder / f"{mode}-warmup.log").open("w") as log:
                        subprocess.run(
                            ["k6", "run", "--quiet", "benchmarks/k6/sentiment.js"],
                            env={
                                **env,
                                "RELAY_PROFILE": "smoke",
                                "RELAY_WARMUP_ONLY": "1",
                            },
                            cwd=ROOT,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                            check=True,
                        )
                    time.sleep(16)
                    if mode == "dynamic":
                        eventually(
                            lambda: (
                                ready_at(1) and scalar("relay_stage7:demand_rps") == 0
                            ),
                            "autoscaler warm floor not quiet",
                            seconds=120,
                        )
                    print(f"Pair {pair} {mode} ready", flush=True)
                    write_json(
                        folder / f"{mode}-startup.json",
                        {
                            "at": datetime.now(UTC).isoformat(),
                            "desired": deployment()["spec"]["replicas"],
                            "registry": operator("status", "--model", "sentiment"),
                        },
                    )
                    run_trace(folder / mode, env, metrics, plan["trace"])
        finally:
            set_dynamic(POLICY)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    comparison(parser.parse_args().output)


if __name__ == "__main__":
    main()
