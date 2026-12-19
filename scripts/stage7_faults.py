"""Check HPA fallback and unschedulable capacity using the isolated kind lab."""

import argparse
from datetime import datetime, UTC
import json
from pathlib import Path
import time
from urllib.parse import urlencode

from run_stage3_baseline import ROOT, write_json
from run_stage7 import TARGET, deployment, gateway_metrics, make_env, monitoring, ready_at, run_trace, sample, scalar, set_dynamic
from stage6_e2e import eventually, forward, kube, names, request


def unavailable_metrics():
    return scalar("relay_stage7:demand_rps") is None and scalar("relay_stage7:pressure_items") is None


def read_external(path):
    hpa = json.loads(kube("get", "hpa", TARGET, "-o", "json"))
    metrics = {}
    for spec in hpa["spec"]["metrics"]:
        name = spec["external"]["metric"]["name"]
        q = urlencode({"labelSelector": f"scaledobject.keda.sh/name={TARGET}"})
        value = json.loads(kube("get", "--raw", f"/apis/external.metrics.k8s.io/v1beta1/namespaces/relay-stage6/{name}?{q}"))
        metrics[name] = value["items"]
        assert spec["external"]["target"]["type"] == "AverageValue" and value["items"]
    write_json(path, metrics)
    return metrics


def fallback(out, endpoints):
    out.mkdir()
    assert scalar("relay_stage7:demand_rps") == 0 and scalar("relay_stage7:pressure_items") == 0
    read_external(out / "quiet-external-metrics.json")
    gateways = names("relay.dev/role=gateway")
    assert len(gateways)==2
    marked = []
    started = time.monotonic()
    try:
        kube("label", "pod", gateways[0], "relay.dev/telemetry=off")
        marked.append(gateways[0])
        eventually(lambda: scalar('count(up{job="relay-gateways"} == 1)') == 1 and unavailable_metrics(),
                   "partial coverage did not remove the scaling metrics")
        partial = sample()
        def is_fallback():
            conditions = json.loads(kube("get", "scaledobject", TARGET, "-o", "json"))["status"]["conditions"]
            return next((c for c in conditions if c["type"]=="Fallback" and c["status"]=="True"),None)
        condition = eventually(is_fallback,"KEDA did not enter fallback",seconds=65)
        eventually(lambda: ready_at(2), "fallback did not provision and warm two replicas", seconds=85)
        warm = round(time.monotonic()-started,2)
        read_external(out / "fallback-external-metrics.json")
        kube("label", "pod", gateways[1], "relay.dev/telemetry=off")
        marked.append(gateways[1])
        eventually(lambda: scalar('count(up{job="relay-gateways"} == 1)') is None and unavailable_metrics(),
                   "complete scrape loss retained a scaling metric")
        assert ready_at(2)
        served=[request(address+"/v1/models/sentiment/predict",{"text":"The service works well."})[0]
                for address in endpoints]
        assert served == [200,200], served
        summary = {"partial_scrape":partial,"all_scrapes_missing":True,"fallback_condition":condition,
                   "fallback_ready_seconds":warm,"fallback_replicas":2,"prediction_statuses":served}
    finally:
        for name in marked:
            kube("label","pod",name,"relay.dev/telemetry-")
    eventually(lambda: scalar("relay_stage7:demand_rps") == 0, "quiet series missing after restoring scrapes")
    eventually(lambda: ready_at(1), "restored telemetry did not return to the warm floor", seconds=100)
    summary["recovered_ready"] = 1
    write_json(out / "summary.json", summary)
    print("Partial and total scrape loss triggered safe fallback. Both gateways still served.",flush=True)


def scheduling(out, endpoints):
    out.mkdir()
    nodes = json.loads(kube("get", "nodes", "-o", "json"))["items"]
    assert len(nodes)==1 and nodes[0]["metadata"]["name"]=="relay-stage6-control-plane"
    node = nodes[0]
    assert not node["spec"].get("unschedulable",False)
    match = "relay.dev/model=sentiment,relay.dev/version=v1"
    started = datetime.now(UTC)
    kube("cordon", node["metadata"]["name"])
    try:
        run_trace(out / "cordoned", make_env(endpoints), gateway_metrics(endpoints),
                  [{"phase":"cordoned","seconds":40,"rate":24}])
        pods = json.loads(kube("get","pods","-l",match,"-o","json"))["items"]
        failures = [p["metadata"]["name"] for p in pods for cond in p["status"].get("conditions", [])
                    if cond["type"]=="PodScheduled" and cond.get("reason")=="Unschedulable"]
        assert failures, "no Pending replica reached the scheduler"
        pending = deployment()
        assert pending["spec"]["replicas"] > pending["status"].get("readyReplicas",0)
        (out/"events.txt").write_text(kube("get","events","--field-selector","reason=FailedScheduling"))
        write_json(out/"cordoned-deployment.json",pending)
    finally:
        kube("uncordon", node["metadata"]["name"])
    eventual = eventually(lambda: deployment() if deployment()["status"].get("readyReplicas",0)>1 else None,
                          "no replica became ready after uncordoning", seconds=60)
    write_json(out/"summary.json", {"trigger_utc":started.isoformat(),"unschedulable_pods":failures,
                                  "desired_during_fault":pending["spec"]["replicas"],
                                  "ready_during_fault":pending["status"].get("readyReplicas",0),
                                  "ready_after_uncordon":eventual["status"]["readyReplicas"]})
    eventually(lambda: ready_at(1), "scheduling drill did not return to floor",seconds=110)
    print("The cordoned node left real replicas Pending. Workers warmed after uncordon.",flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("--manifest",type=Path,default=ROOT/"deploy/stage7/scaledobject.yaml")
    parser.add_argument("--only",nargs="+",choices=["fallback","scheduling"],default=["fallback","scheduling"])
    args=parser.parse_args()
    args.output.mkdir(parents=True)
    with monitoring(args.output), forward(args.output) as endpoints:
        set_dynamic(args.manifest.resolve())
        eventually(lambda: scalar("relay_stage7:demand_rps") == 0, "fresh quiet series never appeared")
        for drill in args.only:
            {"fallback":fallback,"scheduling":scheduling}[drill](args.output/drill,endpoints)


if __name__=="__main__":
    main()
