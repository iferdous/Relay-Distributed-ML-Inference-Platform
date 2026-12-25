"""Drive real predictions directly through both gateways in Relay's dedicated kind lab."""

import argparse
import json
import math
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from stage6_e2e import LAB, K, forward, kube, names, operator

MODEL = "embedding"
STABLE = "v1"
CANDIDATE = "v3"
TEXT = "Fresh apples taste good."


def utc():
    return datetime.now(UTC).isoformat()


def private_check(out):
    import grpc

    from relay.v1 import inference_pb2 as pb
    from relay.v1 import inference_pb2_grpc as rpc

    vectors = []
    with ExitStack() as stack:
        for i, version in enumerate((STABLE, CANDIDATE)):
            port = 18180 + i
            log = stack.enter_context((out / f"golden-{version}.log").open("w"))
            process = subprocess.Popen(
                [
                    *K,
                    "port-forward",
                    f"service/relay-{MODEL}-{version}",
                    f"{port}:50051",
                ],
                stdout=log,
                stderr=log,
            )

            def stop(proc):
                proc.terminate()
                proc.wait(timeout=5)

            stack.callback(stop, process)
            channel = stack.enter_context(grpc.insecure_channel(f"localhost:{port}"))
            grpc.channel_ready_future(channel).result(timeout=10)
            client = rpc.InferenceStub(channel)
            info = client.Describe(pb.DescribeRequest(), timeout=2)
            assert (
                info.model,
                info.version,
                info.schema_revision,
                info.input_width,
            ) == (MODEL, version, 1, 128)
            result = client.PredictBatch(
                pb.PredictBatchRequest(
                    model=MODEL,
                    version=version,
                    schema_revision=1,
                    items=[
                        pb.PredictItem(
                            request_id="private-check",
                            embedding=pb.SentimentInput(text=TEXT),
                        )
                    ],
                ),
                timeout=2,
            )
            v = list(result.results[0].embedding.values)
            assert (
                result.version == version
                and len(v) == 384
                and abs(sum(x * x for x in v) - 1) < 1e-4
            )
            vectors.append(v)
    diff = max(abs(x - y) for x, y in zip(*vectors))
    assert diff < 1e-5
    return vectors[0], diff


class Study:
    def __init__(self, out, gateways, addresses, golden, *, interval=0.6):
        self.out, self.gateways, self.addresses, self.golden = (
            out,
            gateways,
            addresses,
            golden,
        )
        self.interval = interval
        self.rows = []
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.revision = next(
            r["revision"] for r in operator("routes") if r["model"] == MODEL
        )
        self.events = []
        self.prefix = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        self.start = time.monotonic()

    def elapsed(self):
        return round(time.monotonic() - self.start, 4)

    def send(self, i):
        begin = self.elapsed()
        req = Request(
            self.addresses[i] + "/v1/models/embedding/predict",
            data=json.dumps({"text": TEXT}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            try:
                response = urlopen(req, timeout=2)
            except HTTPError as e:
                response = e
            with response:
                data = json.load(response)
                vec = data.get("prediction", {}).get("embedding", [])
                served = data.get("version", "")
                correct = len(vec) == len(self.golden) and all(
                    math.isfinite(x) and abs(x - y) < 1e-5
                    for x, y in zip(vec, self.golden)
                )
                row = {
                    "ID": data["request_id"],
                    "Gateway": self.gateways[i],
                    "Revision": int(response.headers.get("X-Relay-Route-Revision", 0)),
                    "Assigned": response.headers.get("X-Relay-Assigned-Version", ""),
                    "Served": served,
                    "Status": response.status,
                    "Correct": correct,
                }
        except (OSError, ValueError, KeyError) as e:
            row = {
                "ID": "",
                "Gateway": self.gateways[i],
                "Revision": 0,
                "Assigned": "",
                "Served": "",
                "Status": 0,
                "Correct": False,
                "Error": str(e),
            }
        end = self.elapsed()
        row.update(
            At=utc(), Millis=round((end - begin) * 1000, 2), Start=begin, End=end
        )
        with self.lock:
            self.rows.append(row)

    def traffic(self, i):
        self.stop.wait(i * self.interval / 2)
        while not self.stop.is_set():
            start = time.monotonic()
            self.send(i)
            self.stop.wait(max(0, self.interval - time.monotonic() + start))

    def rows_now(self):
        with self.lock:
            return list(self.rows)

    def record(self, label, **fields):
        event = dict(label=label, t=self.elapsed(), utc=utc(), **fields)
        self.events.append(event)
        (self.out / "events.json").write_text(json.dumps(self.events, indent=2) + "\n")
        print(label, fields, flush=True)
        return event

    def command(self, action, samples=None, **kwargs):
        old = self.revision
        args = [
            "rollout",
            "--model",
            MODEL,
            "--version",
            CANDIDATE,
            "--action",
            action,
            "--expected",
            str(old),
            "--operation",
            f"{self.prefix}-{action}-{old}",
        ]
        if action == "observe":
            args += ["--weight-bps", "2500", "--golden-verified"]
        begin = self.elapsed()

        def execute():
            result = subprocess.run(
                [*K, "exec", "-i", "deploy/relay-operator", "--", "/relayctl", *args],
                check=False,
                input=json.dumps(samples) if samples is not None else "",
                capture_output=True,
                text=True,
                timeout=12,
            )
            if result.returncode:
                raise RuntimeError(result.stderr)
            return json.loads(result.stdout)

        receipt = execute()
        end = self.elapsed()
        assert execute() == receipt, "operation replay changed its receipt"
        self.revision = receipt["Revision"]
        self.record(action, begin=begin, reply=end, receipt=receipt)
        return receipt, begin

    def switched(self, begin, version=None, gateways=None):
        required = gateways or self.gateways
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            first = {}
            for r in self.rows_now():
                if (
                    r["Gateway"] in required
                    and r["Start"] >= begin
                    and r["Revision"] == self.revision
                    and r["Status"] == 200
                    and r["Correct"]
                    and (not version or r["Served"] == version)
                ):
                    first.setdefault(r["Gateway"], round(r["End"] - begin, 4))
            if len(first) == len(required):
                return self.record("switch", revision=self.revision, seconds=first)
            time.sleep(0.05)
        raise RuntimeError(
            f"no confirmed prediction for revision {self.revision}: {first}"
        )

    def samples(self, after=0):
        return [
            {k: v for k, v in r.items() if k not in {"Start", "End", "Error"}}
            for r in self.rows_now()
            if r["Revision"] == self.revision and r["Start"] >= after
        ]

    def watch(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(min(0.5, end - time.monotonic()))

    def run(self, scenario, resume_held=False):
        if not resume_held:
            self.command("prepare")
        else:
            latest = operator("rollout-history", "--model", MODEL)[-1]
            assert (latest["State"], latest["Candidate"], latest["Revision"]) == (
                "held",
                CANDIDATE,
                self.revision,
            )
        _, t = self.command("observe")
        self.switched(t)
        if scenario == "healthy":
            # Empty observation explicitly suspends exposure before reopening.
            receipt, _ = self.command("decide", [])
            assert receipt["State"] == "held"
            _, t = self.command("observe")
            self.switched(t)
            kube("rollout", "restart", "deploy/relay-registry")
            kube("rollout", "status", "deploy/relay-registry", "--timeout=90s")
            self.watch(5)
            window = self.elapsed()
            self.watch(68)
            receipt, t = self.command("decide", self.samples(window))
            if receipt["State"] != "promoted":
                self.switched(t, STABLE)
                raise RuntimeError(f"Release did not qualify: {receipt}")
            self.switched(t, CANDIDATE)
            self.watch(4)
            receipt, t = self.command("rollback")
        else:
            svc = "svc/relay-embedding-v3"
            selector = {"spec": {"selector": {"relay.dev/stage8-fault": "absent"}}}
            if (
                "relay.dev/stage8-fault"
                in json.loads(kube("get", svc, "-o", "json"))["spec"]["selector"]
            ):
                raise RuntimeError("candidate already has a fault selector")
            try:
                fault = self.record("candidate-endpoints-withdrawn")["t"]
                kube("patch", svc, "--type=merge", "-p", json.dumps(selector))
                limit = time.monotonic() + 45
                while time.monotonic() < limit:
                    samples = self.samples(fault)
                    failed = [
                        s
                        for s in samples
                        if s["Assigned"] == CANDIDATE and s["Status"] == 503
                    ]
                    assigned = [s for s in samples if s["Assigned"] == CANDIDATE]
                    controls = [s for s in samples if s["Assigned"] == STABLE]
                    p95 = (
                        sorted(s["Millis"] for s in controls)[
                            math.ceil(0.95 * len(controls)) - 1
                        ]
                        if controls
                        else math.inf
                    )
                    if (
                        len(failed) >= 5
                        and len(failed) >= 0.8 * len(assigned)
                        and len(controls) >= 10
                        and sum(
                            s["Correct"] and s["Served"] == STABLE for s in controls
                        )
                        / len(controls)
                        >= 0.99
                        and p95 <= 250
                        and {s["Gateway"] for s in samples} == set(self.gateways)
                    ):
                        break
                    time.sleep(0.1)
                receipt, t = self.command("decide", self.samples(fault))
                assert receipt["State"] == "rolled_back", receipt
                self.switched(t, STABLE)
            finally:
                selector["spec"]["selector"]["relay.dev/stage8-fault"] = None
                kube("patch", svc, "--type=merge", "-p", json.dumps(selector))
        self.switched(t, STABLE)
        self.watch(8)
        rows = [r for r in self.rows_now() if r["Start"] >= self.events[-1]["t"]]
        assert len(rows) >= 20 and all(
            r["Correct"] and r["Served"] == STABLE and r["Revision"] == self.revision
            for r in rows
        )
        self.record("stable-tail", count=len(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=["healthy", "fault"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--resume-held", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    operator(
        "register",
        "--model",
        MODEL,
        "--version",
        CANDIDATE,
        archive=LAB / "embedding.tar",
    )
    operator(
        "deploy",
        "--model",
        MODEL,
        "--version",
        CANDIDATE,
        "--replicas",
        "2",
        "--actor",
        "stage8",
    )
    operator("wait", "--model", MODEL, "--version", CANDIDATE)
    golden, diff = private_check(args.output)
    with forward(args.output) as addresses, ThreadPoolExecutor(max_workers=2) as pool:
        study = Study(args.output, names("relay.dev/role=gateway"), addresses, golden)
        study.record("private-golden", max_abs_difference=diff, gateways=study.gateways)
        tasks = [pool.submit(study.traffic, i) for i in range(2)]
        try:
            study.run(args.scenario, args.resume_held)
        finally:
            study.stop.set()
            for task in tasks:
                task.result()
            (args.output / "requests.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in study.rows_now())
            )


if __name__ == "__main__":
    main()
