"""Drive and audit fixed windows through both real Kubernetes gateways."""

import argparse
import hashlib
import json
import random
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from statistics import median

from stage6_e2e import forward, names, request

from drift.observer import collect, open_db, seal
from drift.policy import GRACE, ROOT, WINDOW, read_reference

PHASES = (
    "normal",
    "normal",
    "normal",
    "shift",
    "shift",
    "recovery",
    "recovery",
    "sparse",
    "missing",
)


def sleep_until(utc):
    time.sleep(max(0, utc - time.time()))


def workload():
    rows = json.loads((ROOT / "fixtures/sentiment/replay.json").read_text())
    normal = [r["text"] for r in rows]
    long = [r["text"] for r in rows if r["bucket"] == "long"]
    shift = [" ".join([text] * 3) for text in long]
    return normal, shift


def push(address, texts, start, amount, offset):
    summary = Counter()
    durations = []
    rows = []
    for i, text in enumerate(texts[:amount]):
        sleep_until(start + 0.4 + offset + i * (WINDOW - 1) / amount)
        try:
            status, body, elapsed = request(
                address + "/v1/models/sentiment/predict", {"text": text}
            )
            if status == 200:
                assert body["version"] == "v1" and body["prediction"]["label"] in (
                    "positive",
                    "negative",
                )
        except OSError:
            status, elapsed = 0, 0
        summary[str(status)] += 1
        if elapsed:
            durations.append(round(elapsed * 1000, 3))
        rows.append({"status": status, "end": time.time()})
    return {
        "http": dict(summary),
        "latency_ms": durations,
        "last_completion": max(r["end"] for r in rows),
        "p50_ms": round(median(durations), 2) if durations else None,
    }


def experiment(out, addresses, gateways):
    ref = read_reference()
    normal, shift = workload()
    seed = 6209
    rng = random.Random(seed)
    sources = {name: f"http://127.0.0.1:{19160 + i}" for i, name in enumerate(gateways)}
    report = {"reference": ref["id"], "seed": seed, "sources": gateways, "windows": []}
    # Start only once the selected gateways can expose the new private endpoint.
    test_start = (int(time.time()) // WINDOW - 1) * WINDOW
    assert all(collect(sources, test_start).values()), "enable --drift on every gateway"
    first = (int(time.time()) // WINDOW + 1) * WINDOW
    with ThreadPoolExecutor(max_workers=2) as clients:
        schedule = []
        for index, phase in enumerate(PHASES):
            start = first + index * WINDOW
            amount = 4 if phase == "sparse" else 36
            # Two deterministic shuffled cycles plus one full cycle preserve the baseline mixture.
            corpus = normal if phase != "shift" else shift
            jobs = [
                clients.submit(
                    push,
                    address,
                    [
                        text
                        for _ in range(amount // len(corpus) + 1)
                        for text in rng.sample(corpus, len(corpus))
                    ],
                    start,
                    amount,
                    offset * 0.21,
                )
                for offset, address in enumerate(addresses)
            ]
            schedule.append((start, phase, jobs))
        for start, phase, jobs in schedule:
            status = [job.result() for job in jobs]
            sleep_until(start + WINDOW + GRACE)
            ran = {
                key: url
                for key, url in sources.items()
                if phase != "missing" or key != gateways[1]
            }
            source_rows = {**dict.fromkeys(sources), **collect(ran, start)}
            # Reopen SQLite on every window to exercise restart and durable streak continuity.
            with closing(open_db(out / "drift.sqlite")) as con:
                result = seal(con, start, source_rows, ref)[0]
                assert seal(con, start, source_rows, ref)[0] == result
            record = {
                "phase": phase,
                "start": start,
                "sealed_at": time.time(),
                "traffic": status,
                "raw": source_rows,
                "result": result,
            }
            report["windows"].append(record)
            (out / "run.json").write_text(json.dumps(report, indent=2) + "\n")
            print(
                phase,
                result["state"],
                result["sample_count"],
                result["offered"],
                {
                    k: round(v["score"], 4) if v["score"] is not None else None
                    for k, v in result["features"].items()
                },
                flush=True,
            )
    original = [w for w in report["windows"] if w["phase"] == "normal"]
    assert all(
        w["result"]["state"] == "stable" and not w["result"]["alert"] for w in original
    )
    altered = [w for w in report["windows"] if w["phase"] == "shift"]
    assert altered[0]["result"]["state"] == "watch"
    assert altered[1]["result"]["state"] == "shifted"
    assert {"length", "truncation"} <= set(altered[1]["result"]["alert"]["features"])
    assert report["windows"][6]["result"]["recovered"]
    assert report["windows"][7]["result"]["state"] == "insufficient"
    failed = report["windows"][8]
    assert failed["result"]["state"] == "unhealthy" and all(
        j["http"] == {"200": 36} for j in failed["traffic"]
    )
    report["detection_seconds"] = round(
        altered[-1]["sealed_at"] - altered[0]["start"], 3
    )
    report["reference_sha256"] = hashlib.sha256(
        (ROOT / "fixtures/sentiment/drift-reference.json").read_bytes()
    ).hexdigest()
    (out / "run.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        "Passed; drift detected after",
        report["detection_seconds"],
        "seconds.",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with forward(args.output) as addresses:
        experiment(args.output, addresses, names("relay.dev/role=gateway"))


if __name__ == "__main__":
    main()
