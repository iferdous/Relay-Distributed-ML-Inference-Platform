"""Measure client outcomes and external probes during scoped kind recovery drills."""

import argparse
import json
import os
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from run_stage3_baseline import K6, ROOT, summarize, write_json
from run_stage7 import THRESHOLDS, set_dynamic, set_fixed
from run_stage10 import PLAN, provenance
from stage6_e2e import K, eventually, kube, request

ORIGIN = "http://127.0.0.1:19180"
BASE = ORIGIN + "/api/v1/namespaces/relay-stage6/services/http:relay-gateway:http/proxy"
POLICY = ROOT / "deploy/stage7/scaledobject.yaml"


@contextmanager
def probe_path(out):
    with (out / "proxy.log").open("w") as log:
        proc = subprocess.Popen(
            [*K, "proxy", "--address=127.0.0.1", "--port=19180"],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            eventually(
                lambda: request(BASE + "/readyz")[0] == 200,
                "Kubernetes Service proxy unavailable",
            )
            yield
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def inventory():
    doc = json.loads(
        kube(
            "--request-timeout=3s",
            "get",
            "pods",
            "-l",
            "relay.dev/role in (worker,gateway)",
            "-o",
            "json",
        )
    )
    return [
        {
            "name": p["metadata"]["name"],
            "role": p["metadata"]["labels"]["relay.dev/role"],
            "model": p["metadata"]["labels"].get("relay.dev/model"),
            "version": p["metadata"]["labels"].get("relay.dev/version"),
            "ready": not p["metadata"].get("deletionTimestamp")
            and any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in p["status"].get("conditions", [])
            ),
            "exit_codes": {
                c["name"]: c.get("lastState", {}).get("terminated", {}).get("exitCode")
                for c in p["status"].get("containerStatuses", [])
            },
            "restarts": sum(
                s["restartCount"] for s in p["status"].get("containerStatuses", [])
            ),
        }
        for p in doc["items"]
        if p["status"].get("phase") not in {"Succeeded", "Failed"}
    ]


def read_probe(endpoint):
    started = time.time()
    try:
        code, _, elapsed = request(BASE + endpoint)
    except (OSError, ValueError):
        code, elapsed = 0, time.time() - started
    return {"time": started, "status": code, "latency_ms": round(elapsed * 1000, 2)}


def monitor(stop, samples, probes, interval):
    while not stop.is_set():
        begin = time.monotonic()
        probes.append({"live": read_probe("/healthz"), "ready": read_probe("/readyz")})
        try:
            samples.append({"time": time.time(), "pods": inventory()})
        except subprocess.CalledProcessError as error:
            samples.append({"time": time.time(), "error": type(error).__name__})
        stop.wait(max(0, interval - time.monotonic() + begin))


def trigger(scenario, candidates):
    if scenario == "control":
        return {"invoked_epoch": time.time(), "target": None}
    role = "gateway" if scenario == "gateway_restart" else "worker"
    active = [
        p
        for p in candidates
        if p["ready"]
        and p["role"] == role
        and (role == "gateway" or (p["model"], p["version"]) == ("sentiment", "v1"))
    ]
    if len(active) < 2:
        raise RuntimeError(f"need two ready {role} replicas before injection")
    victim = min(active, key=lambda p: p["name"])
    if scenario == "worker_kill":
        pod = json.loads(kube("get", "pod", victim["name"], "-o", "json"))
        container = next(
            c for c in pod["status"]["containerStatuses"] if c["name"] == "inference"
        )
        match = re.fullmatch(r"containerd://([a-f0-9]{64})", container["containerID"])
        if (
            not match
            or pod["spec"]["nodeName"] != "relay-stage6-control-plane"
            or not container["ready"]
        ):
            raise RuntimeError(
                "cannot identify the ready inference container on the dedicated node"
            )
        at = time.time()
        # The runtime signals container PID 1 from outside its PID namespace.
        subprocess.run(
            [
                "docker",
                "exec",
                "relay-stage6-control-plane",
                "ctr",
                "-n",
                "k8s.io",
                "tasks",
                "kill",
                "--signal",
                "SIGKILL",
                match[1],
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
    else:
        at = time.time()
        kube("delete", "pod", victim["name"], "--wait=false")
    return {"invoked_epoch": at, "reply_epoch": time.time(), "target": victim}


def count(pods, role):
    return sum(
        p["ready"]
        and p["role"] == role
        and (role == "gateway" or (p["model"], p["version"]) == ("sentiment", "v1"))
        for p in pods
    )


def lab_ready():
    pods = inventory()
    return count(pods, "gateway") == 2 and count(pods, "worker") == 2


def trial(out, scenario, spec):
    out.mkdir()
    duration = spec["seconds_per_trial"]
    env = {
        **os.environ,
        "RELAY_BASE_URLS": BASE,
        "RELAY_EXPECTED_VERSION": "v1",
        "RELAY_CHECK_GOLDENS": "1",
        "RELAY_PROFILE": "steady",
        "RELAY_STEADY_RPS": str(spec["offered_rps"]),
        "RELAY_STEADY_DURATION": f"{duration}s",
    }
    eventually(lab_ready, "steady deployment did not recover", seconds=150)
    with (out / "warmup.log").open("w") as warm:
        subprocess.run(
            ["k6", "run", "--quiet", K6],
            env={**env, "RELAY_PROFILE": "smoke", "RELAY_WARMUP_ONLY": "1"},
            cwd=ROOT,
            stdout=warm,
            stderr=subprocess.STDOUT,
            check=True,
        )
    raw = out / "metrics.json.gz"
    probes, samples = [], []
    stopping = threading.Event()
    sampler = threading.Thread(
        target=monitor, args=(stopping, samples, probes, spec["probe_interval_s"])
    )
    sampler.start()
    try:
        with (
            (out / "k6.log").open("w") as log,
            subprocess.Popen(
                ["k6", "run", "--quiet", "--out", f"json={raw}", K6],
                env={**env, "RELAY_WARMUP_ONLY": "0"},
                cwd=ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
            ) as job,
        ):
            time.sleep(spec["trigger_after_s"])
            if job.poll() is not None:
                raise RuntimeError("k6 ended before the incident")
            event = trigger(scenario, inventory())
            write_json(
                out / "incident.json",
                {"scenario": scenario, "duration": duration, **event},
            )
            if job.wait(timeout=duration + 12) not in (0, 99):
                raise RuntimeError(f"k6 failed; inspect {out / 'k6.log'}")
    finally:
        stopping.set()
        sampler.join()
        write_json(out / "probes.json", probes)
        write_json(out / "pods.json", samples)
    result = summarize(raw, duration, THRESHOLDS)
    if result["dropped_iterations"] or result["golden_mismatches"]:
        raise RuntimeError(f"unqualified incident trial: {result}")
    write_json(out / "summary.json", result)
    eventually(lab_ready, "pool did not return to two ready replicas", seconds=150)
    print(scenario, result["issued"], result["valid"], result["p95_ms"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    out = parser.parse_args().output
    out.mkdir(parents=True, exist_ok=False)
    write_json(out / "manifest.json", provenance())
    spec = json.loads(PLAN.read_text())["reliability"]
    with probe_path(out):
        try:
            set_fixed(spec["fixed_workers"])
            for scenario in spec["scenarios"]:
                trial(out / scenario, scenario, spec)
        finally:
            set_dynamic(POLICY)


if __name__ == "__main__":
    main()
