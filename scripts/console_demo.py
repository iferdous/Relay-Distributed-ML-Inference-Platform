"""Exercise both adapters and a bounded traffic burst in Relay's isolated local kind lab."""

import argparse
import concurrent.futures
import json
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
K = [
    "kubectl",
    "--kubeconfig",
    str(ROOT / ".relay/stage6/kubeconfig"),
    "--context",
    "kind-relay-stage6",
    "-n",
    "relay-stage6",
]
BASE = "http://127.0.0.1:8170"


def call(model):
    start = time.monotonic()
    try:
        response = urlopen(
            Request(
                BASE + "/api/predict/" + model,
                data=b'{"text":"The service was excellent."}',
                headers={"Content-Type": "application/json"},
            ),
            timeout=6,
        )
    except HTTPError as err:
        response = err
    with response:
        data = json.load(response)
        pred = data.get("prediction", {})
        return {
            "model": model,
            "http": response.status,
            "version": data.get("version"),
            "request_id": data.get("request_id"),
            "ms": round(1000 * (time.monotonic() - start), 1),
            "label": pred.get("label"),
            "dimensions": len(pred.get("embedding", [])),
        }


def kubectl(*args):
    return subprocess.check_output([*K, *args], text=True, timeout=150)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replace-worker",
        action="store_true",
        help="Replace one of two ready local embedding pods under traffic",
    )
    args = parser.parse_args()
    for model in ("sentiment", "embedding"):
        result = call(model)
        print(json.dumps(result), flush=True)
        assert result["http"] == 200 and (
            result["label"] == "positive"
            if model == "sentiment"
            else result["dimensions"] == 384
        )
    victim = None
    if args.replace_worker:
        endpoint = kubectl(
            "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"
        )
        if not endpoint.startswith("https://127.0.0.1:"):
            raise RuntimeError("A loopback kind API endpoint is required.")
        node = json.loads(
            kubectl("get", "node", "relay-stage6-control-plane", "-o", "json")
        )
        if (
            node["metadata"]["labels"].get("kubernetes.io/hostname")
            != "relay-stage6-control-plane"
        ):
            raise RuntimeError("Unexpected kind node identity.")
        pods = json.loads(
            kubectl(
                "get",
                "pods",
                "-l",
                "relay.dev/model=embedding,relay.dev/version=v1",
                "-o",
                "json",
            )
        )["items"]
        ready = [
            p
            for p in pods
            if not p["metadata"].get("deletionTimestamp")
            and any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in p["status"].get("conditions", [])
            )
        ]
        if len(ready) < 2:
            raise RuntimeError("Two ready local embedding workers required.")
        victim = ready[0]["metadata"]["name"]
    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for tick in range(12):
            batch = [pool.submit(call, "embedding") for _ in range(4)]
            if tick == 3 and victim:
                kubectl("delete", "pod", victim, "--wait=false")
                print(
                    json.dumps(
                        {"event": "worker replacement requested", "pod": victim}
                    ),
                    flush=True,
                )
            for task in batch:
                row = task.result()
                print(json.dumps(row), flush=True)
                rows.append(row)
            time.sleep(0.35)
    if victim:
        kubectl("rollout", "status", "deploy/relay-embedding-v1", "--timeout=120s")
    assert any(r["http"] == 200 and r["dimensions"] == 384 for r in rows[16:])
    print(
        json.dumps(
            {"issued": len(rows), "successful": sum(r["http"] == 200 for r in rows)}
        )
    )


if __name__ == "__main__":
    main()
