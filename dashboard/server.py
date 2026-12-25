"""Loopback-only developer console. All backend destinations and queries are fixed."""

import argparse
import json
import math
import mimetypes
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import ClassVar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from evidence import ROOT, trials

HERE = Path(__file__).resolve().parent
KUBE = [
    "kubectl",
    "--kubeconfig",
    str(ROOT / ".relay/stage6/kubeconfig"),
    "--context",
    "kind-relay-stage6",
    "-n",
    "relay-stage6",
    "--request-timeout=4s",
]
MODELS = ("sentiment", "embedding")
LIMIT = 2 * 1024 * 1024
RATE = "sum(rate(relay_gateway_requests_total[1m]))"
BUCKETS = "sum by (le) (rate(relay_gateway_http_duration_seconds_bucket[1m]))"
QUERIES = {
    "throughput": RATE,
    "goodput": "sum(rate(relay_gateway_timely_successes_total[1m]))",
    "p95": f"1000 * histogram_quantile(0.95, {BUCKETS})",
    "p99": f"1000 * histogram_quantile(0.99, {BUCKETS})",
    "errors": f'100 * (1 - (sum(rate(relay_gateway_requests_total{{status="200"}}[1m])) or vector(0)) / {RATE})',
    "queue": "sum(relay_model_queue_items)",
    "batch": "sum(rate(relay_batcher_batch_size_sum[1m])) / sum(rate(relay_batcher_batch_size_count[1m]))",
    "fill": "100 * sum(rate(relay_batcher_batch_size_sum[1m])) / sum(rate(relay_batcher_batch_size_count[1m]) * on(instance) relay_batcher_configured_cap)",
    "buckets": BUCKETS,
    "ready": "relay_worker_ready",
    "active": "relay_worker_active",
    "cpu": 'rate(process_cpu_seconds_total{job="relay-workers"}[1m])',
    "rss": 'process_resident_memory_bytes{job="relay-workers"} / 1048576',
    "workerBatch": "rate(relay_worker_batch_size_sum[1m]) / rate(relay_worker_batch_size_count[1m])",
    "coverage": 'up{job="relay-gateways"}',
}
INVENTORY = """SELECT coalesce(json_agg(row_to_json(v)), '[]') FROM (
 SELECT m.model, m.version, m.digest, m.profile, m.schema_revision,
 m.manifest->'runtime'->>'precision' AS precision, m.manifest->'source'->>'repository' AS source,
 coalesce(o.condition,'registered') AS condition, o.ready, o.desired AS desired_replicas,
 coalesce(s.version=m.version,false) AS stable
 FROM model_versions m LEFT JOIN observed_deployments o USING(model,version)
 LEFT JOIN stable_routes s ON s.model=m.model ORDER BY m.model,m.version) v"""


def read_json(url, body=None):
    request = Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        stream = urlopen(request, timeout=4)
    except HTTPError as exc:
        stream = exc
    with stream:
        data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("Upstream response too large")
        return stream.status, json.loads(data)


def kube(*args):
    result = subprocess.run([*KUBE, *args], capture_output=True, check=True, timeout=6)
    return json.loads(result.stdout)


def finite(value):
    value = float(value)
    return value if math.isfinite(value) else None


def telemetry(port):
    # A single vector query gives every tile the same evaluation timestamp.
    query = " or ".join(
        f'label_replace(({expr}), "series", "{key}", "", "")'
        for key, expr in QUERIES.items()
    )
    base = f"http://127.0.0.1:{port}/api/v1/"

    def fetch(path, params):
        code, result = read_json(base + path + "?" + urlencode(params))
        if code != 200 or result.get("status") != "success":
            raise ValueError("Prometheus query failed")
        return result["data"]["result"]

    now = int(time.time())
    instant = fetch("query", {"query": query, "time": now})
    history = fetch(
        "query_range", {"query": RATE, "start": now - 300, "end": now, "step": 5}
    )
    points = [[t, finite(v)] for t, v in history[0]["values"]] if history else []
    return {
        "at": now,
        "history": points,
        "samples": [
            {"labels": s["metric"], "value": finite(s["value"][1])} for s in instant
        ],
    }


def events():
    items = kube("get", "events", "-o", "json")["items"]

    def event(row):
        return {
            "time": row.get("lastTimestamp")
            or row.get("eventTime")
            or row["metadata"]["creationTimestamp"],
            "reason": row["reason"],
            "object": row["involvedObject"]["name"],
        }

    return sorted(map(event, items), key=lambda e: e["time"], reverse=True)[:12]


@lru_cache(maxsize=1)
def evidence():
    return trials()


def drift_reports():
    db = Path(
        os.environ.get("RELAY_DRIFT_DB", ROOT / ".relay/stage9/drift.sqlite")
    ).resolve()
    if not db.is_file():
        return {"windows": [], "alerts": []}
    try:
        with closing(
            sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as connection:
            windows = [
                json.loads(row[0])
                for row in connection.execute(
                    "SELECT report FROM windows ORDER BY start DESC, version LIMIT 30"
                )
            ]
            alerts = [
                {"opened": opened, "recovered": recovered, **json.loads(evidence)}
                for opened, recovered, evidence in connection.execute(
                    "SELECT opened,recovered,evidence FROM alerts ORDER BY opened DESC LIMIT 20"
                )
            ]
    except sqlite3.Error as error:
        raise ValueError("drift history unavailable") from error
    return {"windows": windows, "alerts": alerts}


@lru_cache(maxsize=1)
def final_study():
    report = ROOT / "benchmarks/stage10/summary.json"
    return json.loads(report.read_text()) if report.is_file() else None


class Console(BaseHTTPRequestHandler):
    cache: ClassVar[dict] = {}
    lock = Lock()
    slots = BoundedSemaphore(8)

    def reply(self, status, data, mime="application/json"):
        body = (
            data
            if isinstance(data, bytes)
            else json.dumps(data, allow_nan=False).encode()
        )
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def local(self):
        hosts = {
            f"{name}:{self.server.server_port}" for name in ("localhost", "127.0.0.1")
        }
        host = self.headers.get("Host", "")
        if (
            host not in hosts
            or self.headers.get("Origin", "http://" + host) != "http://" + host
        ):
            self.reply(403, {"error": "Use the local console origin."})
            return False
        return True

    def do_GET(self):
        if not self.local():
            return
        assets = {
            "/": "index.html",
            "/app.js": "dist/app.js",
            "/style.css": "style.css",
            "/mark.svg": "mark.svg",
        }
        if self.path in assets:
            file = HERE / assets[self.path]
            if not file.exists():
                self.reply(503, {"error": "Build dashboard assets with npm run build."})
                return
            self.reply(
                200,
                file.read_bytes(),
                mimetypes.guess_type(file)[0] or "application/octet-stream",
            )
            return
        readers = {
            "/api/trials": evidence,
            "/api/final-study": final_study,
            "/api/drift": drift_reports,
            "/api/scaling": lambda: json.loads(
                (ROOT / "benchmarks/stage7/comparison.json").read_text()
            ),
            "/api/live": lambda: telemetry(self.server.prom_port),
            "/api/models": lambda: kube(
                "exec",
                "statefulset/relay-postgres",
                "--",
                "psql",
                "-XAt",
                "-U",
                "relay",
                "-d",
                "relay",
                "-c",
                INVENTORY,
            ),
            "/api/events": events,
        }
        if self.path not in readers:
            self.reply(404, {"error": "Unknown resource."})
            return
        self.observe(readers[self.path])

    def observe(self, reader):
        with self.lock:
            cached = self.cache.get(self.path)
        if cached and time.monotonic() - cached[0] < 5:
            self.reply(200, cached[1])
            return
        if not self.slots.acquire(blocking=False):
            self.reply(429, {"error": "Console is busy."})
            return
        try:
            data = reader()
            with self.lock:
                self.cache[self.path] = time.monotonic(), data
            self.reply(200, data)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            self.reply(
                503,
                {
                    "error": "Source unavailable. Check the Relay lab and loopback port forwards."
                },
            )
        finally:
            self.slots.release()

    def do_POST(self):
        if not self.local():
            return
        if self.path not in {f"/api/predict/{m}" for m in MODELS}:
            self.reply(404, {"error": "Unknown prediction route."})
            return
        if self.headers.get_content_type() != "application/json":
            self.reply(415, {"error": "Expected JSON."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= 16384:
            self.reply(
                413, {"error": "Prediction body exceeds the allowed size or is empty."}
            )
            return
        if not self.slots.acquire(blocking=False):
            self.reply(429, {"error": "Console is busy."})
            return
        try:
            model = self.path.split("/")[-1]
            status, result = read_json(
                f"http://127.0.0.1:{self.server.gateway_port}/v1/models/{model}/predict",
                self.rfile.read(length),
            )
            self.reply(status, result)
        except (ValueError, OSError, URLError):
            self.reply(503, {"error": "Gateway unavailable. Check the port forward."})
        finally:
            self.slots.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8170)
    parser.add_argument("--gateway-port", type=int, default=18080)
    parser.add_argument("--prom-port", type=int, default=19090)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Console)
    server.gateway_port, server.prom_port = args.gateway_port, args.prom_port
    server.serve_forever()
