"""Validate or profile the private Stage 2 worker over HTTP."""

import argparse
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "sentiment"


def call(base, path, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = Request(base + path, data=data, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(request, timeout=2)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.load(response)


def wait_for_worker(base, failed=False):
    deadline = monotonic() + 35
    expected = (503, "failed") if failed else (200, "ready")
    while monotonic() < deadline:
        try:
            status, payload = call(base, "/readyz")
            if (status, payload["state"]) == expected:
                return payload
            if not failed and payload["state"] == "failed":
                raise RuntimeError("Worker failed startup. Inspect the container logs.")
        except OSError:
            pass
        sleep(0.05)
    raise RuntimeError(f"Worker did not reach {expected[1]}.")


def verify_fixtures(base):
    cases = json.loads((FIXTURES / "contract-cases.json").read_text())
    observed = {}
    request_ids = set()
    for case in cases:
        body = case["body"]
        text = body.get("text")
        if isinstance(text, dict):
            body = {**body, "text": text["repeat"] * text["count"]}
        status, payload = call(base, "/internal/predict", body)
        assert status == case["status"], (case["id"], status, payload)
        assert payload["request_id"] and payload["request_id"] not in request_ids
        request_ids.add(payload["request_id"])
        if status == 200:
            assert (payload["model"], payload["version"]) == ("sentiment", "v1")
            prediction = payload["prediction"]
            assert prediction["label"] in {"positive", "negative"}
            assert 0 <= prediction["confidence"] <= 1
            if "expected_label" in case:
                assert prediction["label"] == case["expected_label"], case["id"]
                observed[case["id"]] = prediction
            if "expected_truncation" in case:
                assert payload["truncated"] == case["expected_truncation"], case["id"]
        else:
            assert payload["code"] == {400: "invalid_request", 413: "request_too_large"}[status]
    return len(cases), observed


def distribution(values):
    values = sorted(values)
    return {f"p{p}": round(values[math.ceil(p * len(values) / 100) - 1], 3) for p in (50, 95)}


def profile(base, count):
    corpus = json.loads((FIXTURES / "replay.json").read_text())
    phases = {phase: [] for phase in ("preprocess", "inference", "postprocess", "http_round_trip")}
    for index in range(count + 5):
        text = corpus[index % len(corpus)]["text"]
        started = monotonic()
        status, payload = call(base, "/internal/predict", {"text": text})
        elapsed_ms = (monotonic() - started) * 1_000
        assert status == 200, status
        if index < 5:
            continue
        for phase, elapsed in {**payload["timing_ms"], "http_round_trip": elapsed_ms}.items():
            phases[phase].append(elapsed)
    return {phase: distribution(values) for phase, values in phases.items()}


def probe_burst(base):
    arrivals = Barrier(8)

    def send(_):
        arrivals.wait(timeout=5)
        return call(base, "/internal/predict", {"text": "I like this product. " * 124})[0]

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(send, range(8)))
    assert all(code in (200, 429) for code in statuses) and 200 in statuses, statuses
    return {str(code): statuses.count(code) for code in (200, 429)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--expect-failed", action="store_true")
    mode.add_argument("--ready-only", action="store_true")
    parser.add_argument("--profile-requests", type=int, default=0)
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    state = wait_for_worker(base, failed=args.expect_failed)
    if args.ready_only:
        print(json.dumps(state))
        return
    live, _ = call(base, "/healthz")
    assert live == 200
    if args.expect_failed:
        code, _ = call(base, "/internal/predict", {"text": "Safe sample text."})
        assert code == 503
        print(json.dumps({"state": state["state"], "live": live, "predict": code}))
        return

    cases, predictions = verify_fixtures(base)
    report = {
        "fixture_cases": cases, "predictions": predictions, "startup_ms": state["startup_ms"],
        "burst_statuses": probe_burst(base),
    }
    if args.profile_requests > 0:
        report["profile_requests"] = args.profile_requests
        report["timing_ms"] = profile(base, args.profile_requests)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
