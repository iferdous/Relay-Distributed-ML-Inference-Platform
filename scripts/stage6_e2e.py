"""Exercise Relay's full model lifecycle inside the isolated relay-stage6 kind cluster."""

import argparse
import contextlib
from datetime import UTC, datetime
import json
import math
from pathlib import Path
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / ".relay/stage6"
K = ["kubectl", "--kubeconfig", str(LAB / "kubeconfig"), "--context", "kind-relay-stage6", "-n", "relay-stage6"]


def kube(*args, **kwargs):
    return subprocess.run([*K, *args], capture_output=True, text=True, check=True, **kwargs).stdout


def operator(*args, archive=None, fail=None):
    command = [*K, "exec", "-i", "deploy/relay-operator", "--", "/relayctl", *args]
    with archive.open("rb") if archive else contextlib.nullcontext(None) as stream:
        run = subprocess.run(command, stdin=stream, capture_output=True, timeout=150)
    if fail:
        error = run.stderr.decode()
        assert run.returncode and fail in error, (args, run.stdout.decode(), error)
        return {"message": error.splitlines()[0]}
    if run.returncode:
        raise RuntimeError(f"{args}: {run.stdout.decode()} {run.stderr.decode()}")
    return json.loads(run.stdout) if run.stdout.strip() else None


def request(url, data=None):
    started = time.monotonic()
    req = Request(url, data=json.dumps(data).encode() if data else None, headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=3) as reply:
            return reply.status, json.load(reply), time.monotonic() - started
    except HTTPError as error:
        with error:
            return error.code, json.load(error), time.monotonic() - started


def predict(address, model, text, version="v1"):
    code, body, _ = request(f"{address}/v1/models/{model}/predict", {"text": text})
    assert code == 200 and body["model"] == model and body["version"] == version, (code, body)
    assert body["request_id"]
    return body["prediction"]


def eventually(action, message, seconds=70):
    stop = time.monotonic() + seconds
    last = None
    while time.monotonic() < stop:
        try:
            value = action()
            if value:
                return value
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            last = error
        time.sleep(.2)
    raise RuntimeError(f"{message}: {last}")


def names(label):
    pods = json.loads(kube("get", "pods", "-l", label, "-o", "json"))["items"]
    return sorted(p["metadata"]["name"] for p in pods if "deletionTimestamp" not in p["metadata"])


@contextlib.contextmanager
def forward(out):
    children = []
    try:
        pods = eventually(lambda: names("relay.dev/role=gateway"), "gateway pods never appeared")
        assert len(pods) == 2, pods
        for offset, name in enumerate(pods):
            port, metrics = 18160 + offset, 19160 + offset
            with (out / f"port-forward-{offset}.log").open("w") as stream:
                proc = subprocess.Popen([*K, "port-forward", "--address", "127.0.0.1", f"pod/{name}",
                                         f"{port}:8080", f"{metrics}:9090"], stdout=stream, stderr=subprocess.STDOUT)
            children.append(proc)
        addresses = [f"http://127.0.0.1:{18160+i}" for i in range(2)]
        for address in addresses:
            eventually(lambda: request(address + "/healthz")[0] == 200, "gateway liveness unavailable")
        yield addresses
    finally:
        for proc in children:
            proc.terminate()
        for proc in children:
            proc.wait(timeout=5)


def exercise(out, addresses):
    report = {"started_utc": datetime.now(UTC).isoformat()}
    report["cluster"] = json.loads(kube("version", "-o", "json"))["serverVersion"]["gitVersion"]
    assert [request(a + "/readyz")[0] for a in addresses] == [503, 503]
    registrations = {}
    for model in ("sentiment", "embedding"):
        result = operator("register", "--model", model, archive=LAB / f"{model}.tar")
        registrations[model] = result
        count = "2" if model == "sentiment" else "1"
        intent = operator("deploy", "--model", model, "--replicas", count, "--actor", "stage6-e2e")
        repeated = operator("deploy", "--model", model, "--replicas", count, "--actor", "stage6-e2e")
        assert repeated == intent and intent["generation"] == 1
    assert operator("register", "--model", "embedding", archive=LAB / "embedding.tar") == registrations["embedding"]
    report["immutable_conflict"] = operator("register", "--model", "embedding", archive=LAB / "invalid-embedding.tar",
                                            fail="immutable model version")
    report["registered"] = registrations
    report["first_status"] = [operator("wait", "--model", model) for model in registrations]
    kube("rollout", "status", "deployment/relay-gateway", "--timeout=120s")
    report["stable_routes"] = operator("routes")
    assert {(r["model"], r["version"]) for r in report["stable_routes"]} == {("sentiment", "v1"), ("embedding", "v1")}
    # Kubernetes Deployment readiness allows either model to keep serving.
    # Verify both route revisions reached both gateways before the contract test.
    for address in addresses:
        for model in registrations:
            eventually(
                lambda: request(f"{address}/v1/models/{model}/predict", {"text":"Warm route verification."})[0] == 200,
                f"{model} never became reachable at {address}",
            )
    report["predictions"] = []
    for address in addresses:
        assert request(address + "/readyz")[0] == 200
        positive = predict(address, "sentiment", "I love this product. The service was excellent.")
        negative = predict(address, "sentiment", "It broke immediately. I regret purchasing it.")
        sentences = ["I like fresh apples.", "Fresh apples taste good.", "This router forwards Internet packets."]
        vectors = [predict(address, "embedding", sentence) for sentence in sentences]
        assert positive["label"] == "positive" and negative["label"] == "negative"
        assert all(v["dimensions"] == len(v["embedding"]) == 384 for v in vectors)
        norms = [math.sqrt(sum(x*x for x in v["embedding"])) for v in vectors]
        assert all(abs(x-1) < 1e-5 for x in norms)
        a,b,c = [v["embedding"] for v in vectors]
        related = sum(x*y for x,y in zip(a,b,strict=True))
        unrelated = sum(x*y for x,y in zip(a,c,strict=True))
        assert related > unrelated
        report["predictions"].append({"sentiment_labels": [positive["label"], negative["label"]],
                                      "dimensions":384, "norms":norms, "related_cosine":related, "unrelated_cosine":unrelated})
    # Pause the single writer, then prove an intent from another pod survives it.
    kube("scale", "deploy/relay-registry", "--replicas=0")
    try:
        eventually(lambda: not names("relay.dev/role=registry"), "controller did not stop")
        intent = operator("deploy", "--model", "embedding", "--replicas", "2", "--actor", "stage6-restart")
        assert intent["generation"] == 2 and operator("status", "--model", "embedding")["condition"] == "pending"
        dep = json.loads(kube("get", "deploy/relay-embedding-v1", "-o", "json"))
        assert dep["spec"]["replicas"] == 1
    finally:
        kube("scale", "deploy/relay-registry", "--replicas=1")
    report["replayed_deployment"] = operator("wait", "--model", "embedding")
    assert report["replayed_deployment"]["observed_generation"] == 2
    assert report["replayed_deployment"]["ready"] == 2

    initial = names("relay.dev/model=sentiment")
    codes = []
    stop = threading.Event()

    def traffic():
        while not stop.is_set():
            for address in addresses:
                try:
                    result = request(address + "/v1/models/sentiment/predict", {"text":"This was a great experience."})
                    codes.append(result[0])
                except OSError:
                    codes.append(0)
            stop.wait(.33)

    thread = threading.Thread(target=traffic)
    thread.start()
    try:
        kube("rollout", "restart", "deploy/relay-sentiment-v1")
        kube("rollout", "status", "deploy/relay-sentiment-v1", "--timeout=120s")
        final = eventually(lambda: [name for name in names("relay.dev/model=sentiment") if name not in initial],
                           "replacement pods not found")
        assert len(final)==2, final
        time.sleep(2)
    finally:
        stop.set()
        thread.join(timeout=6)
    report["rolling_pod_replacement"] = {"prior":initial,"current":final,"requests":len(codes),
                                         "statuses":{str(code):codes.count(code) for code in set(codes)}}
    assert len(codes)>=8 and codes.count(200) / len(codes) >= .97, report["rolling_pod_replacement"]
    assert operator("routes") == report["stable_routes"], "worker churn changed the stable revision"
    for gateway in names("relay.dev/role=gateway"):
        log = kube("logs", gateway)
        (out / f"{gateway}.log").write_text(log)
        assert any(f'"worker":"{name}/' in log for name in final), "gateway never probed a replacement"

    operator("register", "--model", "embedding", "--version", "v2", archive=LAB / "invalid-embedding.tar")
    operator("deploy", "--model", "embedding", "--version", "v2", "--replicas", "1")
    report["failed_bundle"] = eventually(
        lambda: failed_version("embedding","v2"), "invalid ONNX did not enter failed state")
    assert report["failed_bundle"]["ready"] == 0 and not report["failed_bundle"]["stable"]
    report["failed_activation"] = operator("activate", "--model", "embedding", "--version", "v2",
                                           fail="no recently observed ready workers")
    report["protected_retirement"] = operator("retire", "--model", "embedding", fail="protected")
    operator("retire", "--model", "embedding", "--version", "v2")
    report["retired"] = operator("wait", "--model", "embedding", "--version", "v2")
    assert report["retired"]["replicas"] == 0 and report["retired"]["condition"] == "retired"
    assert operator("routes") == report["stable_routes"]

    kube("scale", "statefulset/relay-postgres", "--replicas=0")
    try:
        eventually(lambda: not names("relay.dev/role=postgres"), "registry database did not stop")
        report["database_outage"] = operator("deploy", "--model", "embedding", "--replicas", "1",
                                             fail="registry database unavailable")
        for address in addresses:
            assert predict(address,"sentiment","That service was excellent.")["label"] == "positive"
            assert predict(address,"embedding","Stable routing must remain available.")["dimensions"] == 384
        report["database_outage"]["served_checks"] = 4
    finally:
        kube("scale", "statefulset/relay-postgres", "--replicas=1")
        kube("rollout", "status", "statefulset/relay-postgres", "--timeout=90s")
    assert operator("routes") == report["stable_routes"]

    binding = json.loads(kube("get", "rolebinding/relay-discovery", "-o", "json"))
    for field in ("uid","resourceVersion","creationTimestamp","managedFields"):
        binding["metadata"].pop(field,None)
    removed = time.monotonic()
    kube("delete", "rolebinding/relay-discovery")
    try:
        for address in addresses:
            assert predict(address, "embedding", "The latest cached route still works.")["dimensions"] == 384
        eventually(lambda: all(request(a+"/readyz")[0]==503 and request(a+"/healthz")[0]==200 for a in addresses),
                   "both gateways must fail closed after discovery TTL", seconds=33)
        report["discovery_outage"] = {"both_expired_seconds":round(time.monotonic()-removed,2)}
    finally:
        kube("create", "-f", "-", input=json.dumps(binding))
    eventually(lambda: all(request(a+"/readyz")[0]==200 for a in addresses), "did not recover after reinstating discovery")
    for address in addresses:
        assert predict(address,"embedding","Fresh Kubernetes discovery is available.")["dimensions"] == 384

    for i in range(2):
        with urlopen(f"http://127.0.0.1:{19160+i}/metrics",timeout=3) as response:
            (out / f"gateway-{i}.prom").write_bytes(response.read())
    for resource in ("deployments","endpointslices","pvc"):
        (out / f"{resource}.json").write_text(kube("get",resource,"-o","json"))
    report["finished_utc"] = datetime.now(UTC).isoformat()
    return report


def failed_version(model, version):
    status = operator("status","--model",model,"--version",version)
    return status if status["condition"]=="failed" else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    out = parser.parse_args().output.resolve()
    out.mkdir(parents=True)
    with forward(out) as addresses:
        report=exercise(out,addresses)
    (out / "summary.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps({k:report[k] for k in ["cluster","rolling_pod_replacement","database_outage","discovery_outage"]},indent=2))


if __name__ == "__main__":
    main()
