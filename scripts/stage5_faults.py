"""Exercise local replica faults with a continuous load trace and hard safety checks."""

import argparse
import gzip
import json
import os
import re
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from run_stage3_baseline import K6, ROOT, metrics_snapshot, summarize, write_json
from run_stage5_benchmark import COMPOSE, await_ready, compose, endpoints, read_metrics

VICTIM = "worker-b"
SURVIVOR = "worker-a"
STEADY_RATE = 6
DURATION = 20
WINDOW = 3
WINDOW_MIN_TIMELY = 15
BURST_END = 12
PREDICTION = b'{"text":"This was a delightful experience."}'


def now():
    return datetime.now(UTC)


def parse(value):
    return datetime.fromisoformat(value)


def utc(value):
    return value.isoformat() if value else None


def ms(first, second):
    return round((second - first).total_seconds() * 1000, 1) if second else None


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def request(url, data=None):
    start = time.monotonic()
    try:
        with urlopen(Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=2) as reply:
            code = reply.status
    except HTTPError as error:
        code = error.code
        error.close()
    return code, round((time.monotonic() - start) * 1000, 1)


def exercise(out, name, env, api, metrics):
    out.mkdir()
    await_ready(metrics["gateway"], (SURVIVOR, VICTIM))
    metrics_snapshot(out, "before", metrics)
    if name in ("drain", "abrupt"):
        # Poll the actual worker RPC occupancy and record the trigger-time reading.
        active_url = metrics[VICTIM]
    else:
        active_url = None
    start = now()
    sample_trace = []
    trigger = restart = confirmed = None
    trigger_active = 0
    disconnected = (name in ("drain", "abrupt", "no-ready"))
    script = "benchmarks/k6/stage5-burst.js" if name == "saturation" else K6
    cmd = ["k6", "run", "--quiet", "--out", f"json={out / 'metrics.json.gz'}", script]
    with (out / "k6.log").open("w") as stream:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
        epoch = time.monotonic()
        try:
            # Give the generator four seconds of uninterrupted control traffic.
            if disconnected:
                time.sleep(4)
                if active_url:
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        text = read_metrics(active_url)
                        active = re.search(r"^relay_worker_active ([\d.]+)$", text, re.M)
                        trigger_active = int(float(active[1])) if active else 0
                        if trigger_active:
                            break
                        time.sleep(.015)
                trigger = now()
                if name == "drain":
                    compose(env, "stop", VICTIM)
                elif name == "abrupt":
                    compose(env, "kill", "-s", "SIGKILL", VICTIM)
                else:
                    compose(env, "stop", SURVIVOR, VICTIM)
                if name == "no-ready":
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        if request(api + "/readyz")[0] == 503:
                            confirmed = now()
                            break
                        time.sleep(.05)
                    check(confirmed is not None, "gateway never observed zero ready workers")
                    liveness = request(api + "/healthz")
                    refusals = [request(api + "/v1/models/sentiment/predict", PREDICTION) for _ in range(3)]
                    write_json(out / "zero-ready.json", {"live": liveness, "predictions": refusals})
                    check(liveness[0] == 200 and all(code == 503 and latency < 200 for code, latency in refusals),
                          f"zero-ready behavior failed: {liveness}, {refusals}")
                time.sleep(3)
                restart = now()
                compose(env, "start", *( (SURVIVOR, VICTIM) if name == "no-ready" else (VICTIM,) ))
                await_ready(metrics["gateway"], (SURVIVOR, VICTIM))
            while proc.poll() is None and time.monotonic() - epoch < 45:
                text = read_metrics(metrics["gateway"])
                queued = re.search(r"^relay_batcher_queued_items ([\d.]+)$", text, re.M)
                bytes_ = re.search(r"^relay_batcher_queued_bytes ([\d.]+)$", text, re.M)
                if queued and bytes_:
                    sample_trace.append([utc(now()), int(float(queued[1])), int(float(bytes_[1]))])
                time.sleep(.12)
            check(proc.wait(timeout=10) in (0, 99), f"k6 could not complete {name}")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
    write_json(out / "queue-samples.json", sample_trace)
    metrics_snapshot(out, "after", metrics)
    out.joinpath("gateway.log").write_text(subprocess.check_output(
        [*COMPOSE, "logs", "--no-color", "--no-log-prefix", "--since", utc(start), "gateway"],
        cwd=ROOT, env=env, text=True))
    for worker in (SURVIVOR, VICTIM):
        out.joinpath(worker + ".log").write_text(subprocess.check_output(
            [*COMPOSE, "logs", "--no-color", "--no-log-prefix", "--since", utc(start), worker],
            cwd=ROOT, env=env, text=True))
    counts = subprocess.check_output([*COMPOSE, "ps", "-q"], cwd=ROOT, env=env, text=True).split()
    inspect = subprocess.check_output(
        ["docker", "inspect", "--format", "{{.Name}} OOMKilled={{.State.OOMKilled}} restarts={{.RestartCount}}", *counts],
        cwd=ROOT, env=env, text=True)
    peaks = {}
    for worker in (SURVIVOR, VICTIM):
        peaks[worker] = int(subprocess.check_output(
            [*COMPOSE, "exec", "-T", worker, "cat", "/sys/fs/cgroup/memory.peak"], cwd=ROOT, env=env, text=True))
    out.joinpath("container-state.txt").write_text(inspect)
    report = analyze(out, name, start, trigger, restart, confirmed, trigger_active, sample_trace, peaks)
    write_json(out / "summary.json", report)
    print(f"{name}: {report['client']['status_counts']}, retry items={report['retry_items']}, "
          f"recovered after {report['recovery_window_confirmed_ms_from_anchor']} ms", flush=True)
    return report


def points(path):
    with gzip.open(path, "rt") as stream:
        for line in stream:
            event = json.loads(line)
            if event["type"] == "Point":
                yield event["metric"], event["data"]


def recovery(timely, outcomes, anchor, issued_end):
    # Complete consecutive one-second buckets following the event, with zero
    # invalid HTTP outcomes and at least 15 timely results across three buckets.
    for second in range(int((issued_end - anchor).total_seconds()) - WINDOW + 1):
        start = anchor + timedelta(seconds=second)
        end = start + timedelta(seconds=WINDOW)
        counts = [sum(start + timedelta(seconds=i) <= t < start + timedelta(seconds=i+1) for t in timely)
                  for i in range(WINDOW)]
        statuses = [code for t, code in outcomes if start <= t < end]
        if min(counts) >= 4 and sum(counts) >= WINDOW_MIN_TIMELY and statuses and set(statuses) == {"200"}:
            return start, end
    return None, None


def analyze(out, name, start, trigger, restart, confirmed, trigger_active, samples, peaks):
    raw = out / "metrics.json.gz"
    thresholds = json.loads((ROOT / "benchmarks/workload.json").read_text())["thresholds"]
    client = summarize(raw, 21 if name == "saturation" else DURATION, thresholds)
    check(client["dropped_iterations"] == client["golden_mismatches"] == 0, f"invalid generator trial: {client}")
    issued, timely, outcomes, phases = [], [], [], {}
    for metric, point in points(raw):
        timestamp = parse(point["time"])
        tags = point.get("tags", {})
        if metric == "relay_issued":
            issued.append(timestamp)
        elif metric == "relay_timely_predictions" and point["value"]:
            timely.append(timestamp)
        elif metric == "http_reqs":
            code = tags["status"]
            outcomes.append((timestamp, code))
            phases.setdefault(tags["scenario"], Counter())[code] += 1
    messages = [json.loads(line) for line in out.joinpath("gateway.log").read_text().splitlines() if line.startswith("{")]
    attempts = [event for event in messages if event.get("msg") == "worker_attempt"]
    states = [event for event in messages if event.get("msg") == "worker_state" and event["worker"] == VICTIM]
    check(attempts, f"no real worker attempts recorded for {name}")
    called = Counter(request_id for event in attempts for request_id in event["request_ids"])
    check(max(called.values()) <= 2,
          "a request exceeded the two-attempt bound")
    attempts_per_request = sum(called.values()) / client["issued"]
    retries = sum(len(event["request_ids"]) for event in attempts if event["attempt"] == 2)
    primary_attempt = {request_id: event for event in attempts if event["attempt"] == 1
                       for request_id in event["request_ids"]}
    for event in attempts:
        if event["attempt"] == 2:
            for request_id in event["request_ids"]:
                first = primary_attempt[request_id]
                check(first["worker"] != event["worker"] and first["result"] == "Unavailable",
                      f"ineligible retry on {request_id}")
    detected = rerouted = replacement = last_victim = completed_during_notice = None
    during = None
    if name == "saturation":
        anchor = min(issued) + timedelta(seconds=BURST_END)
        check(phases["burst"]["429"] > 0 and samples, f"saturation did not demonstrate bounded overload: {phases}")
        check(max(entry[1] for entry in samples) <= 64 and max(entry[2] for entry in samples) <= 512*1024,
              "scheduler exceeded configured queue limit")
        check("OOMKilled=true" not in out.joinpath("container-state.txt").read_text(), "a lab container OOMed")
    else:
        anchor = restart if name == "no-ready" else trigger
        expected = {"drain": {"draining"}, "abrupt": {"unreachable", "quarantined"},
                    "no-ready": {"draining", "unreachable"}}[name]
        detected = next((parse(event["time"]) for event in states if event["state"] in expected
                         and parse(event["time"]) >= trigger), None)
        replacement = next((parse(event["time"]) for event in states if event["state"] == "ready"
                            and parse(event["time"]) >= restart), None)
        check(detected and replacement, f"{name} misses detection or warm replacement: {states}")
        check(not any(event["worker"] == VICTIM and detected < parse(event["assigned_at"]) < replacement
                      for event in attempts), "new work assigned after victim was observed out of rotation")
        last_victim = max((parse(event["assigned_at"]) for event in attempts if event["worker"] == VICTIM
                           and parse(event["assigned_at"]) < replacement), default=None)
        rerouted = min((parse(event["assigned_at"]) for event in attempts if event["worker"] == SURVIVOR
                        and event["result"] == "OK" and trigger <= parse(event["assigned_at"]) < restart), default=None)
        during = Counter(code for t, code in outcomes if trigger <= t < replacement)
        if name != "no-ready":
            check(rerouted is not None and during["200"] > 0, "warm survivor did not serve during replica failure")
            check(trigger_active > 0, "fault trigger missed active inference")
        if name == "drain":
            completed_during_notice = sum(len(event["request_ids"]) for event in attempts
                                          if event["worker"] == VICTIM and event["result"] == "OK"
                                          and parse(event["assigned_at"]) < detected <= parse(event["time"]))
    recovered, verified = recovery(timely, outcomes, anchor, max(issued))
    check(recovered is not None, f"{name} did not recover for {WINDOW} consecutive seconds")
    report = {
        "drill":name, "client":client, "client_status_by_scenario":phases, "started_utc":utc(start),
        "trigger_utc":utc(trigger), "victim_active_at_trigger":trigger_active,
        "detected_utc":utc(detected), "last_victim_dispatch_utc":utc(last_victim),
        "first_survivor_success_assigned_utc":utc(rerouted), "restart_utc":utc(restart),
        "warm_replacement_utc":utc(replacement), "readyz_503_utc":utc(confirmed),
        "recovery_anchor_utc":utc(anchor), "recovery_started_utc":utc(recovered), "recovery_verified_utc":utc(verified),
        "detect_ms_from_trigger":ms(trigger,detected) if trigger else None,
        "survivor_success_assignment_ms_from_trigger":ms(trigger,rerouted) if trigger else None,
        "replacement_warm_ms_from_restart":ms(restart,replacement) if restart else None,
        "recovery_window_start_ms_from_anchor":ms(anchor,recovered),
        "recovery_window_confirmed_ms_from_anchor":ms(anchor,verified),
        "client_status_during_incident":during, "drain_completions_after_observation":completed_during_notice,
        "retry_items":retries, "worker_attempt_items_per_issued_request":round(attempts_per_request,5),
        "observed_peak_queue_items":max((entry[1] for entry in samples), default=None),
        "observed_peak_queue_bytes":max((entry[2] for entry in samples), default=None),
        "worker_memory_peak_bytes":peaks,
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    choices = ("drain", "abrupt", "saturation", "no-ready")
    parser.add_argument("--select", nargs="+", choices=choices, default=choices)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    api, metrics = endpoints(os.environ)
    env = {**os.environ, "RELAY_BASE_URL":api, "RELAY_CHECK_GOLDENS":"1", "RELAY_EXPECTED_VERSION":"v1",
           "RELAY_PROFILE":"steady", "RELAY_STEADY_RPS":str(STEADY_RATE), "RELAY_STEADY_DURATION":f"{DURATION}s",
           "RELAY_BATCH_SIZE":"4", "RELAY_ROUTING_POLICY":"least-outstanding",
           "RELAY_ROUTING_LOG_ATTEMPTS":"true"}
    report = []
    for name in args.select:
        # Delay the victim only where we need to hit in-flight inference.
        # A load burst and a cold restart use the healthy, uniform control.
        profile = {**env, "RELAY_SLOW_MS":"150" if name in ("drain", "abrupt") else "0"}
        compose(profile, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "60")
        report.append(exercise(output / name, name, profile, api, metrics))
    write_json(output / "drills.json", report)


if __name__ == "__main__":
    main()
