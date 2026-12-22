"""Verify stale-canary expiry and promoted-release recovery with two real serving gateways."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path

from stage6_e2e import eventually, forward, kube, names
from stage8_live import CANDIDATE, MODEL, STABLE, Study, operator, private_check

TEST = "relay-stage8-isolated"
SERVING_LABEL = "relay.dev/stage8-serving"


def select_serving(value):
    patch = {"spec": {"selector": {SERVING_LABEL: value}}}
    kube("patch", "svc/relay-gateway", "--type=merge", "-p", json.dumps(patch))


def bind():
    kube(
        "create",
        "rolebinding",
        TEST,
        "--role=relay-discovery",
        f"--serviceaccount=relay-stage6:{TEST}",
    )


@contextmanager
def gateway_pair():
    deploy = json.loads(kube("get", "deploy/relay-gateway", "-o", "json"))
    if deploy["spec"]["replicas"] != 2 or len(names("relay.dev/role=gateway")) != 2:
        raise RuntimeError("Isolation drill requires the original two-gateway lab")
    svc = json.loads(kube("get", "svc/relay-gateway", "-o", "json"))
    if SERVING_LABEL in svc["spec"]["selector"]:
        raise RuntimeError("A prior isolation drill still owns the Service selector")
    template = deploy["spec"]["template"]
    template["metadata"]["labels"][SERVING_LABEL] = "enabled"
    template["spec"]["serviceAccountName"] = TEST
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": TEST, "labels": template["metadata"]["labels"]},
        "spec": template["spec"],
    }
    with ExitStack() as cleanup, ExitStack() as pod_lifecycle:
        kube("create", "serviceaccount", TEST)
        cleanup.callback(kube, "delete", "serviceaccount", TEST)
        bind()
        cleanup.callback(kube, "delete", "rolebinding", TEST, "--ignore-not-found")
        kube("create", "-f", "-", input=json.dumps(pod))
        pod_lifecycle.callback(kube, "delete", "pod", TEST, "--ignore-not-found")
        kube("wait", "--for=condition=Ready", "pod/" + TEST, "--timeout=90s")
        kube("scale", "deploy/relay-gateway", "--replicas=1")

        def restore():
            kube("scale", "deploy/relay-gateway", "--replicas=2")
            kube("rollout", "status", "deploy/relay-gateway", "--timeout=120s")

        cleanup.callback(restore)
        eventually(
            lambda: len(names("relay.dev/role=gateway")) == 2,
            "normal pool did not resize",
        )
        kube(
            "label",
            "pod",
            "-l",
            "relay.dev/role=gateway",
            f"{SERVING_LABEL}=enabled",
            "--overwrite",
        )
        cleanup.callback(
            kube, "label", "pod", "-l", "relay.dev/role=gateway", SERVING_LABEL + "-"
        )
        select_serving("enabled")
        cleanup.callback(select_serving, None)
        yield


def in_service():
    slices = json.loads(
        kube(
            "get",
            "endpointslices",
            "-l",
            "kubernetes.io/service-name=relay-gateway",
            "-o",
            "json",
        )
    )["items"]
    return {
        ep["targetRef"]["name"]
        for sl in slices
        for ep in sl.get("endpoints", [])
        if ep.get("conditions", {}).get("ready")
    }


def experiment(s):
    survivor = next(n for n in s.gateways if n != TEST)
    s.command("prepare")
    _, start = s.command("observe")
    s.switched(start)
    eventually(
        lambda: any(
            r["Gateway"] == TEST and r["Served"] == CANDIDATE for r in s.rows_now()
        ),
        "isolated gateway never served a candidate",
    )
    kube("delete", "rolebinding", TEST)
    cut = s.record("discovery-disconnected")["t"]
    s.watch(14)
    stale = [r for r in s.rows_now() if r["Gateway"] == TEST and r["Start"] >= cut + 7]
    if not stale or not all(r["Assigned"] == STABLE and r["Correct"] for r in stale):
        raise RuntimeError(f"stale candidate lease check failed: {stale}")
    s.record("stale-canary-suppressed", stable=len(stale))
    bind()
    eventually(
        lambda: any(
            r["Gateway"] == TEST and r["Start"] >= cut + 14 and r["Served"] == CANDIDATE
            for r in s.rows_now()
        ),
        "gateway never rejoined the canary",
    )
    window = s.elapsed()
    s.watch(95)
    result, start = s.command("decide", s.samples(window))
    assert result["State"] == "promoted", result
    s.switched(start, CANDIDATE)
    kube("delete", "rolebinding", TEST)
    # Let the active short watch end while the promoted stable cache is valid.
    s.watch(6)
    _, start = s.command("rollback")
    s.switched(start, STABLE, [survivor])
    observed = [
        r
        for r in s.rows_now()
        if r["Start"] >= start and r["Gateway"] == TEST and r["Served"] == CANDIDATE
    ]
    assert observed, "expected direct evidence of stale promoted traffic"
    kube("label", "pod", TEST, SERVING_LABEL + "=disabled", "--overwrite")
    eventually(
        lambda: in_service() == {survivor},
        "stale gateway still eligible for Service traffic",
    )
    s.record(
        "removed-from-service",
        since_command=round(s.elapsed() - start, 4),
        old_version_responses=len(observed),
    )
    checkpoint = s.elapsed()
    s.watch(4)
    survivor_rows = [
        r for r in s.rows_now() if r["Gateway"] == survivor and r["Start"] >= checkpoint
    ]
    assert len(survivor_rows) >= 4 and all(
        r["Correct"] and r["Served"] == STABLE for r in survivor_rows
    )
    bind()
    s.record("discovery-restored")
    s.switched(start, STABLE)
    kube("label", "pod", TEST, SERVING_LABEL + "=enabled", "--overwrite")
    eventually(
        lambda: in_service() == set(s.gateways),
        "restored gateway did not rejoin the Service",
    )
    s.record("rejoined", survivor_checks=len(survivor_rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    out = parser.parse_args().output
    out.mkdir(parents=True, exist_ok=False)
    golden, _ = private_check(out)
    with (
        gateway_pair(),
        forward(out) as addresses,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        s = Study(
            out, names("relay.dev/role=gateway"), addresses, golden, interval=0.85
        )
        s.record("pair", gateways=s.gateways, per_gateway_interval_s=s.interval)
        jobs = [pool.submit(s.traffic, i) for i in range(2)]
        try:
            experiment(s)
        finally:
            s.stop.set()
            for job in jobs:
                job.result()
            (out / "requests.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in s.rows_now())
            )
            # On a failed drill always restore stable before removing the lab pod.
            history = operator("rollout-history", "--model", MODEL)
            if (
                history
                and history[-1]["Operation"].startswith(s.prefix + "-")
                and history[-1]["State"]
                in (
                    "observing",
                    "held",
                    "promoted",
                    "preparing",
                )
            ):
                s.command("rollback")


if __name__ == "__main__":
    main()
