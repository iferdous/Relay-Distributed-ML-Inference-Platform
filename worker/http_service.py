"""Private HTTP smoke endpoint for the Stage 2 worker."""

import argparse
import json
import logging
import signal
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Event, Thread
from uuid import uuid4

from .bundle import load_manifest
from .encoding import MAX_BODY_BYTES, InvalidInput
from .inference import InferenceItem, SentimentModel
from .lifecycle import Worker, WorkerOverloaded, WorkerUnavailable

LOGGER = logging.getLogger("relay.worker")


class WorkerServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, address: tuple[str, int], worker: Worker):
        self.worker = worker
        self.connections = BoundedSemaphore(16 + worker.concurrency)
        super().__init__(address, WorkerHandler)

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(3)
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()


class WorkerHandler(BaseHTTPRequestHandler):
    server: WorkerServer

    def log_message(self, format, *args):
        # BaseHTTPRequestHandler would otherwise log the untrusted request line.
        return

    def _respond(self, status: HTTPStatus, payload: dict) -> None:
        data = json.dumps(payload, allow_nan=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    def _error(self, status: HTTPStatus, code: str, request_id: str, message: str) -> None:
        self._respond(status, {"request_id": request_id, "code": code, "message": message})

    def do_GET(self) -> None:
        if self.path not in ("/healthz", "/readyz"):
            self._error(HTTPStatus.NOT_FOUND, "not_found", uuid4().hex, "Unknown worker route.")
            return
        state = self.server.worker.status()
        ready = self.path == "/healthz" or state["state"] == "ready"
        self._respond(HTTPStatus.OK if ready else HTTPStatus.SERVICE_UNAVAILABLE, state)

    def do_POST(self) -> None:
        request_id = uuid4().hex
        if self.path != "/internal/predict":
            self._error(HTTPStatus.NOT_FOUND, "not_found", request_id, "Unknown worker route.")
            return
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
                raise InvalidInput("Exactly one Content-Length header is required.")
            length = int(lengths[0])
            if length > MAX_BODY_BYTES:
                self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request_too_large", request_id,
                            "Request body exceeds the byte limit.")
                return
            if length <= 0 or self.headers.get_content_type() != "application/json":
                raise InvalidInput("A JSON body with Content-Length is required.")
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise InvalidInput("Incomplete request body.")
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict) or set(body) != {"text"}:
                raise InvalidInput("The request must contain only text.")
        except (ValueError, TimeoutError, RecursionError) as error:
            message = str(error) if isinstance(error, InvalidInput) else "Invalid or incomplete JSON request."
            self._error(HTTPStatus.BAD_REQUEST, "invalid_request", request_id, message)
            return

        try:
            model, result = self.server.worker.infer([InferenceItem(request_id, body["text"])])
        except InvalidInput as error:
            self._error(HTTPStatus.BAD_REQUEST, "invalid_request", request_id, str(error))
            return
        except WorkerUnavailable:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "unavailable", request_id, "Worker is not ready.")
            return
        except WorkerOverloaded:
            self._error(HTTPStatus.TOO_MANY_REQUESTS, "overloaded", request_id, "All worker slots are busy.")
            return
        except Exception as error:
            LOGGER.error("inference_failed request_id=%s type=%s", request_id, type(error).__name__)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", request_id, "Inference failed.")
            return

        prediction = result.predictions[0]
        self._respond(HTTPStatus.OK, {
            "request_id": prediction.request_id, "model": model.model, "version": model.version,
            "prediction": {"label": prediction.label, "confidence": prediction.confidence},
            "truncated": prediction.truncated, "timing_ms": asdict(result.timing_ms),
        })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--manifest", type=Path, default=Path("fixtures/sentiment/manifest.json"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--concurrency", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.threads <= 32 or not 1 <= args.concurrency <= 32:
        parser.error("--threads and --concurrency must be between 1 and 32.")

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    worker = Worker(args.concurrency)

    def load() -> SentimentModel:
        return SentimentModel(args.bundle, load_manifest(args.manifest), args.threads)

    with WorkerServer((args.host, args.port), worker) as server:
        serving = Thread(target=server.serve_forever, name="relay-http")
        loader = Thread(target=worker.warm, args=(load,), name="relay-warmup")
        serving.start()
        loader.start()
        stop.wait()
        worker.drain()
        LOGGER.info("draining active=%d", worker.status()["active"])
        server.shutdown()
        serving.join()
        loader.join()


if __name__ == "__main__":
    main()
