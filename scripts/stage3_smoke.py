"""Verify the Stage 3 public contract and real HTTP-to-gRPC inference."""

import argparse
import json
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def request(base, path, body=None, headers=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = Request(base + path, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        response = urlopen(req, timeout=2)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.load(response)


def wait_ready(base):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if request(base, "/readyz")[0] == 200:
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise RuntimeError("The gateway never observed a ready worker.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("--worker-offline", action="store_true")
    args = parser.parse_args()
    path = "/v1/models/sentiment/predict"
    if args.worker_offline:
        assert request(args.base, "/healthz")[0] == 200
        assert request(args.base, "/readyz")[0] == 503
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            status, body = request(args.base, path, {"text": "The worker is down."})
            if (status, body["code"]) == (503, "unavailable"):
                print("The gateway stays live and correctly reports an unavailable worker.")
                return
            # A final call on the dying transport can hit its budget before failure is observed.
            assert (status, body["code"]) == (504, "deadline_exceeded"), (status, body)
            time.sleep(0.1)
        raise RuntimeError("The gateway did not converge to worker unavailable.")

    wait_ready(args.base)
    cases = json.loads((ROOT / "fixtures/sentiment/contract-cases.json").read_text())
    ids = set()
    for case in cases:
        data = case["body"]
        if isinstance(data.get("text"), dict):
            data = {"text": data["text"]["repeat"] * data["text"]["count"]}
        status, body = request(args.base, path, data)
        assert status == case["status"], (case["id"], status, body)
        assert body["request_id"] and body["request_id"] not in ids
        ids.add(body["request_id"])
        if status == 200:
            assert (body["model"], body["version"]) == ("sentiment", "v1")
            assert set(body) == {"request_id", "model", "version", "prediction"}
            if "expected_label" in case:
                assert body["prediction"]["label"] == case["expected_label"]
        else:
            assert body["code"] == {400: "invalid_request", 413: "request_too_large"}[status]

    assert request(args.base, "/v1/models/unknown/predict", {"text": "Valid."})[0] == 404
    status, body = request(args.base, path, {"text": "the " * 127}, {"X-Relay-Timeout-Ms": "1"})
    assert (status, body["code"]) == (504, "deadline_exceeded"), (status, body)
    print(f"All {len(cases)} fixtures pass through Go and gRPC, including model-version and deadline checks.")


if __name__ == "__main__":
    main()
