"""Recompute conclusions from published aggregates and client observations."""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from drift.observer import DDL, seal
from drift.policy import REFERENCE_PATH, read_reference


def audit(path):
    reference = read_reference()
    data = json.loads(path.read_text())
    assert data["reference"] == reference["id"]
    assert (
        data["reference_sha256"]
        == hashlib.sha256(REFERENCE_PATH.read_bytes()).hexdigest()
    )
    phases = defaultdict(Counter)
    latencies = defaultdict(list)
    first_shift = None
    con = sqlite3.connect(":memory:")
    try:
        con.executescript(DDL)
        for w in data["windows"]:
            got = seal(con, w["start"], w["raw"], reference)[0]
            assert got == w["result"], (w["phase"], w["start"])
            assert got["sample_count"] == sum(
                sum(row["versions"].get("v1", {}).get("length", []))
                for name, row in w["raw"].items()
                if row is not None and name not in got["missing_sources"]
            )
            for t in w["traffic"]:
                phases[w["phase"]].update(t["http"])
                latencies[w["phase"]].extend(t["latency_ms"])
            if w["phase"] == "shift" and first_shift is None:
                first_shift = w["start"]
            if got["state"] == "shifted":
                assert (
                    round(w["sealed_at"] - first_shift, 3) == data["detection_seconds"]
                )
        alerts = con.execute(
            "SELECT key,opened,recovered,evidence FROM alerts"
        ).fetchall()
    finally:
        con.close()
    return {
        "windows": [
            {
                k: w["result"][k]
                for k in (
                    "start",
                    "state",
                    "sample_count",
                    "offered",
                    "available_sources",
                    "expected_sources",
                    "completion_fraction",
                    "features",
                    "alert",
                    "recovered",
                )
            }
            | {"phase": w["phase"]}
            for w in data["windows"]
        ],
        "alerts": [
            {
                "key": key,
                "opened": opened,
                "recovered": recovered,
                "evidence": json.loads(evidence),
            }
            for key, opened, recovered, evidence in alerts
        ],
        "detection_seconds": data["detection_seconds"],
        "traffic": {
            k: {
                "http": dict(v),
                "p95_ms": sorted(latencies[k])[
                    max(0, (95 * len(latencies[k]) + 99) // 100 - 1)
                ],
            }
            for k, v in phases.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(audit(parser.parse_args().run), indent=2))
