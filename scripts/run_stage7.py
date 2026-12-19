"""Calibrate worker capacity and run a matched Kubernetes scaling replay."""

import argparse
import contextlib
from datetime import datetime, UTC
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from run_stage3_baseline import ROOT, metrics_snapshot, run_trial, summarize, write_json
from stage6_e2e import K, eventually, forward, kube, operator, request

WORKLOAD = json.loads((ROOT / "benchmarks/workload.json").read_text())
THRESHOLDS = WORKLOAD["thresholds"]
TRACE = "benchmarks/k6/stage7.js"
PROM = "http://127.0.0.1:19170"
TARGET = "relay-sentiment-v1"
SELECTOR = '{namespace="relay-stage6",deployment="relay-sentiment-v1"}'
SIGNALS = {
    "desired": "kube_deployment_spec_replicas" + SELECTOR,
    "ready": "kube_deployment_status_replicas_ready" + SELECTOR,
    "created": "kube_deployment_status_replicas" + SELECTOR,
    "scheduled": 'sum((kube_pod_status_scheduled{namespace="relay-stage6",condition="true"} '
                 'and on(pod,namespace) (kube_pod_status_phase{namespace="relay-stage6",phase=~"Pending|Running"} == 1)) '
                 '* on(pod,namespace) group_left() '
                 'kube_pod_labels{namespace="relay-stage6",label_relay_dev_model="sentiment",label_relay_dev_version="v1"})',
    "pending": 'sum(kube_pod_status_phase{namespace="relay-stage6",phase="Pending"} * on(pod,namespace) '
               'group_left() kube_pod_labels{namespace="relay-stage6",label_relay_dev_model="sentiment",label_relay_dev_version="v1"})',
    "demand": "relay_stage7:demand_rps",
    "pressure": "relay_stage7:pressure_items",
    "coverage": "relay_stage7:scrape_complete",
    "queue": 'sum(relay_model_queue_items{model="sentiment",version="v1"})',
    "inflight": 'sum(relay_model_inflight_items{model="sentiment",version="v1"})',
    "oldest_queue_s": 'max(relay_model_oldest_queue_seconds{model="sentiment",version="v1"})',
    "worker_rss_bytes": 'sum(process_resident_memory_bytes{job="relay-workers",model="sentiment",version="v1"})',
    "worker_cpu_rate": 'sum(rate(process_cpu_seconds_total{job="relay-workers",model="sentiment",version="v1"}[16s]))',
    "hpa_desired": 'kube_horizontalpodautoscaler_status_desired_replicas{namespace="relay-stage6",horizontalpodautoscaler="relay-sentiment-v1"}',
}


def prom(expression):
    with urlopen(PROM + "/api/v1/query?" + urlencode({"query": expression}), timeout=4) as response:
        body = json.load(response)
    assert body["status"] == "success", body
    return body["data"]["result"]


def scalar(expression):
    result = prom(expression)
    assert len(result) <= 1, (expression, result)
    return float(result[0]["value"][1]) if result else None


def sample():
    query = " or ".join(f'label_replace(({expr}),"signal","{name}","__name__",".*")'
                        for name, expr in SIGNALS.items())
    values = {item["metric"]["signal"]: float(item["value"][1]) for item in prom(query)}
    return {"time": datetime.now(UTC).isoformat(), **values}


@contextlib.contextmanager
def monitoring(out):
    with (out / "prom-forward.log").open("w") as log:
        child = subprocess.Popen([*K, "port-forward", "--address", "127.0.0.1", "svc/relay-prometheus", "19170:9090"],
                                 stdout=log, stderr=subprocess.STDOUT)
    try:
        eventually(lambda: scalar("relay_stage7:scrape_complete") == 2, "waiting for two fresh gateway scrapes")
        yield
    finally:
        child.terminate()
        child.wait(timeout=5)


def make_env(addresses):
    return {**os.environ, "RELAY_BASE_URLS": ",".join(addresses), "RELAY_EXPECTED_VERSION": "v1",
            "RELAY_CHECK_GOLDENS": "1", "RELAY_PROFILE": "trace"}


def gateway_metrics(addresses):
    return {f"gateway-{i}": f"http://127.0.0.1:{19160+i}/metrics" for i in range(len(addresses))}


def deployment():
    return json.loads(kube("get", "deploy/" + TARGET, "-o", "json"))


def ready_at(count):
    obj = deployment()
    return (obj["spec"]["replicas"] == count and obj.get("status", {}).get("readyReplicas", 0) == count
            and obj.get("status", {}).get("observedGeneration", 0) >= obj["metadata"]["generation"])


def set_fixed(replicas):
    kube("delete", "scaledobject", TARGET, "--ignore-not-found")
    eventually(lambda: not kube("get", "hpa", TARGET, "--ignore-not-found", "-o", "name").strip(),
               "generated HPA still exists")
    k = deployment()
    if "relay.dev/replica-owner" in k["metadata"].get("annotations", {}):
        kube("annotate", "deploy/" + TARGET, "relay.dev/replica-owner-")
    response = operator("deploy", "--model", "sentiment", "--replicas", str(replicas), "--actor", "stage7-lab")
    eventually(lambda: ready_at(replicas), "fixed worker count did not settle", seconds=100)
    return response


def set_dynamic(manifest):
    set_fixed(1)
    kube("annotate", "deploy/" + TARGET, "relay.dev/replica-owner=hpa")
    try:
        kube("apply", "-f", str(manifest))
        eventually(lambda: kube("get", "hpa", TARGET, "--ignore-not-found", "-o", "name").strip(),
                   "KEDA did not create an HPA")
    except BaseException:
        set_fixed(1)
        raise


def calibrate(out, env, metrics, rates, repeat, seconds):
    set_fixed(1)
    results = []
    for i in range(repeat):
        for rate in rates if i % 2 == 0 else reversed(rates):
            result = run_trial(out / f"r{i+1}-{rate:02}rps", env, {"steady": seconds}, THRESHOLDS,
                               metrics, rate, warmup_latency_gate=False)
            results.append(result)
    passing = [r for r in rates if all(t["passes_aggregate_gate"] for t in results if t["offered_rps"] == r)]
    assert passing, "no rate met the frozen Stage 3 gate in every repetition"
    measured = max(passing)
    target = max(1, int(measured * .75))
    write_json(out / "calibration.json", {"repeat": repeat, "duration_s": seconds, "frozen_targets": THRESHOLDS,
                                         "highest_repeatable_rps": measured, "target_rps": target, "trials": results})
    print(f"Highest repeated SLO-passing rate {measured} rps, demand target {target} rps per replica.")


def demand_count(directory, suffix):
    total = 0
    for file in directory.glob(f"gateway-*-{suffix}.prom"):
        text = file.read_text()
        match = re.search(r'^relay_valid_prediction_requests_total\{model="sentiment",version="v1"\} (\d+(?:\.\d+)?)$', text, re.M)
        if not match:
            raise RuntimeError(f"missing stable demand counter in {file}")
        total += int(float(match[1]))
    return total


def run_trace(directory, env, metrics, phases):
    directory.mkdir()
    raw = directory / "metrics.json.gz"
    with (directory / "timeline.jsonl").open("w") as stream, (directory / "k6.log").open("w") as log:
        metrics_snapshot(directory, "before", metrics)
        stream.write(json.dumps(sample()) + "\n")
        started = datetime.now(UTC).isoformat()
        write_json(directory / "profile.json", {"phases": phases, "started_utc": started})
        with subprocess.Popen(["k6", "run", "--quiet", "--out", f"json={raw}", TRACE],
                              env={**env, "RELAY_STAGE7_PHASES": json.dumps(phases)}, stdout=log, stderr=subprocess.STDOUT) as load:
            while load.poll() is None:
                time.sleep(1.8)
                try:
                    observation = sample()
                except OSError as error:
                    observation = {"time": datetime.now(UTC).isoformat(), "sample_error": type(error).__name__}
                stream.write(json.dumps(observation) + "\n")
                stream.flush()
        if load.returncode not in (0, 99):
            raise RuntimeError(f"k6 failed; inspect {directory / 'k6.log'}")
    metrics_snapshot(directory, "after", metrics)
    finalize_trace(directory, phases, started)


def finalize_trace(directory, phases, started):
    duration = sum(phase["seconds"] for phase in phases)
    result = summarize(directory / "metrics.json.gz", duration, THRESHOLDS)
    assert result["dropped_iterations"] == result["golden_mismatches"] == 0, result
    counted = demand_count(directory, "after") - demand_count(directory, "before")
    # A client transport failure has no HTTP response, so it can occur on
    # either side of gateway validation. A pre-route 503 can also precede
    # version-specific admission. Preserve both as client-visible failures.
    uncertain = result["status_counts"].get("0", 0) + result["status_counts"].get("503", 0)
    assert 0 <= result["issued"] - counted <= uncertain, (counted, result)
    write_json(directory / "summary.json", {**result,"started_utc":started,"phases":phases,
                                              "validated_gateway_demand":counted,
                                              "unobserved_at_gateway":result["issued"]-counted})
    print(f"{directory.name}: {result['issued']} offered, {result['valid']} valid, p95 {result['p95_ms']}ms", flush=True)


def compare(out, env, metrics, manifest, phases, arms):
    for arm in arms:
        if arm == "fixed":
            set_fixed(4)
        else:
            set_dynamic(manifest)
            eventually(lambda: scalar("relay_stage7:demand_rps") == 0, "need a quiet fresh autoscaling baseline")
        run_trace(out / arm, env, metrics, phases)
        if arm == "dynamic":
            obj = json.loads(kube("get", "hpa", TARGET, "-o", "json"))
            write_json(out / arm / "hpa.json", obj)
            write_json(out / arm / "scaledobject.json", json.loads(kube("get", "scaledobject", TARGET, "-o", "json")))
            assert all(metric["external"]["target"]["type"] == "AverageValue" for metric in obj["spec"]["metrics"])
            assert len(obj["spec"]["metrics"]) == 2
            write_json(out / arm / "registry-status.json", operator("status", "--model", "sentiment"))
            timeline = [json.loads(line) for line in (out / arm / "timeline.jsonl").read_text().splitlines()]
            assert max(s.get("ready", 0) for s in timeline) > 1, "scale-up must produce warm replicas"
            last = next(s for s in reversed(timeline) if "ready" in s and "desired" in s)
            assert last.get("ready") == last.get("desired") == 1, "lull must return to the warm floor"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["calibrate", "compare"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--rates", nargs="+", type=int, default=[4, 8, 12, 16])
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--seconds", type=int, default=15)
    parser.add_argument("--arms", nargs="+", choices=["fixed", "dynamic"], default=["fixed", "dynamic"])
    parser.add_argument("--manifest", type=Path, default=ROOT / "deploy/stage7/scaledobject.yaml")
    parser.add_argument("--trace", type=Path, default=ROOT / "benchmarks/stage7/trace.json")
    args = parser.parse_args()
    directory = args.output.resolve()
    directory.mkdir(parents=True)
    with monitoring(directory), forward(directory) as addresses:
        env, metrics = make_env(addresses), gateway_metrics(addresses)
        if args.mode == "calibrate":
            calibrate(directory, env, metrics, args.rates, args.repeat, args.seconds)
        else:
            compare(directory, env, metrics, args.manifest.resolve(), json.loads(args.trace.read_text()), args.arms)


if __name__ == "__main__":
    main()
