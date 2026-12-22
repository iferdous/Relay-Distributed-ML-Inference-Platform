"""Recompute propagation from operator event clocks and real client completions."""

import argparse
import json
from collections import Counter
from pathlib import Path


def audit(directory):
    events = json.loads((directory / "events.json").read_text())
    rows = [
        json.loads(line)
        for line in (directory / "requests.jsonl").read_text().splitlines()
    ]
    gateways = sorted({r["Gateway"] for r in rows})
    assert len(gateways) == 2 and len({r["ID"] for r in rows if r["ID"]}) == sum(
        bool(r["ID"]) for r in rows
    )
    assert all(
        r["Start"] <= r["End"] and (r["Status"] != 200 or r["Assigned"] == r["Served"])
        for r in rows
    )
    report = {
        "requests": len(rows),
        "http": dict(Counter(r["Status"] for r in rows)),
        "gateways": gateways,
        "transitions": [],
    }
    fault = next(
        (e for e in events if e["label"] == "candidate-endpoints-withdrawn"), None
    )
    suppression = next(
        (e for e in events if e["label"] == "stale-canary-suppressed"), None
    )
    if suppression:
        cut = next(e["t"] for e in events if e["label"] == "discovery-disconnected")
        stale = [
            r
            for r in rows
            if r["Gateway"] == "relay-stage8-isolated"
            and r["Start"] >= cut + 7
            and r["End"] <= suppression["t"]
        ]
        assert len(stale) == suppression["stable"]
        assert all(r["Assigned"] == "v1" and r["Correct"] for r in stale)
        report["stale_canary_stable_responses"] = len(stale)
    for e in events:
        if "receipt" not in e:
            continue
        receipt = e["receipt"]
        if e["label"] not in ("rollback", "decide"):
            continue
        state, revision = receipt["State"], receipt["Revision"]
        arm = receipt["Decision"]
        summary = {
            "state": state,
            "revision": revision,
            "reason": receipt["Reason"],
            "decision": arm,
            "command_round_trip_s": round(e["reply"] - e["begin"], 4),
        }
        if state in ("promoted", "rolled_back"):
            expected = (
                receipt["Candidate"] if state == "promoted" else receipt["Original"]
            )
            times = {}
            for pod in gateways:
                selected = [
                    r for r in rows if r["Gateway"] == pod and r["Start"] >= e["begin"]
                ]
                new = [
                    r
                    for r in selected
                    if r["Revision"] == revision
                    and r["Correct"]
                    and r["Served"] == expected
                ]
                if not new:
                    continue
                first = min(new, key=lambda r: r["End"])
                stale = [
                    r
                    for r in selected
                    if r["Revision"] < revision
                    and r["Assigned"] != expected
                    and r["Assigned"]
                ]
                in_flight = [
                    r
                    for r in rows
                    if r["Gateway"] == pod
                    and r["Start"] < e["begin"] <= r["End"]
                    and r["Served"] != expected
                    and r["Correct"]
                ]
                assert all(
                    r["Revision"] >= revision
                    for r in selected
                    if r["Start"] > first["End"] and r["Revision"]
                )
                times[pod] = {
                    "first_confirmed_s": round(first["End"] - e["begin"], 4),
                    "old_version_assignments_from_requests_started_after_command": len(
                        stale
                    ),
                    "old_version_successes_straddling_command": len(in_flight),
                }
            summary["gateways"] = times
            summary["all_confirmed_s"] = (
                max((t["first_confirmed_s"] for t in times.values()), default=None)
                if len(times) == 2
                else None
            )
        if fault and state == "rolled_back":
            summary["fault_to_command_s"] = round(e["begin"] - fault["t"], 4)
            if summary["all_confirmed_s"] is not None:
                summary["fault_to_all_confirmed_s"] = round(
                    summary["fault_to_command_s"] + summary["all_confirmed_s"], 4
                )
        if state == "rolled_back":
            excluded = next(
                (
                    point
                    for point in events
                    if point["label"] == "removed-from-service"
                    and point["t"] > e["begin"]
                ),
                None,
            )
            if excluded:
                summary["service_convergence_s"] = excluded["since_command"]
                summary["isolated_old_version_replies_before_exclusion"] = excluded[
                    "old_version_responses"
                ]
        report["transitions"].append(summary)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(audit(parser.parse_args().run), indent=2))
