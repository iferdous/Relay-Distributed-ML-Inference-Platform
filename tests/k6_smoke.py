"""Exercise the k6 harness using a loopback-only contract stub."""
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PredictionStub(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (
            self.path != "/v1/models/sentiment/predict"
            or not body.get("text")
            or not self.headers.get("X-Relay-Timeout-Ms")
        ):
            self.send_error(400)
            return

        response = json.dumps({
            "request_id": "smoke-request",
            "model": "sentiment",
            "version": "v1",
            "prediction": {"label": "positive", "confidence": 0.9},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def main():
    with ThreadingHTTPServer(("127.0.0.1", 0), PredictionStub) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            env = {
                **os.environ,
                "RELAY_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                "RELAY_PROFILE": "smoke",
                "RELAY_EXPECTED_VERSION": "v1",
            }
            command = ["k6", "run", "--quiet", "benchmarks/k6/sentiment.js"]
            subprocess.run(command, cwd=ROOT, env=env, check=True, timeout=30)
            env["RELAY_EXPECTED_VERSION"] = "different-version"
            invalid = subprocess.run(
                command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=30
            )
            if invalid.returncode != 99 or "relay_valid_prediction" not in invalid.stderr:
                raise RuntimeError(f"Expected version-check threshold failure: {invalid.stderr}")
            print("k6 rejected successful HTTP responses from the wrong model version.")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
