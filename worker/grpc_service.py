"""Private gRPC transport for the unbatched Relay worker."""

import argparse
import logging
import signal
from concurrent import futures
from pathlib import Path
from threading import Event, Thread

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from prometheus_client import CollectorRegistry, Gauge, Histogram, start_http_server

from relay.v1 import inference_pb2 as pb
from relay.v1 import inference_pb2_grpc as rpc

from .bundle import load_manifest
from .encoding import InvalidInput
from .inference import InferenceItem, SentimentModel
from .lifecycle import Worker, WorkerOverloaded, WorkerUnavailable

SERVICE = pb.DESCRIPTOR.services_by_name["Inference"].full_name
MODEL_VERSION = ("sentiment", "v1")
REVISION = 1
MESSAGE_LIMIT = 32 * 1024
LOGGER = logging.getLogger("relay.worker")


class InferenceService(rpc.InferenceServicer):
    def __init__(self, worker: Worker, registry: CollectorRegistry):
        self.worker = worker
        self.phases = Histogram(
            "relay_worker_phase_duration_seconds",
            "Duration of completed worker phases.",
            ["phase"],
            registry=registry,
        )

    def PredictBatch(self, request, context):
        if (request.model, request.version) != MODEL_VERSION or request.schema_revision != REVISION:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown model version or schema revision.")
        if len(request.items) != 1:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "The baseline requires exactly one item.")
        item = request.items[0]
        if not 1 <= len(item.request_id) <= 128 or item.WhichOneof("input") != "sentiment":
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing request ID or inference input.")
        if not context.is_active():
            context.abort(grpc.StatusCode.CANCELLED, "The caller is no longer waiting.")
        try:
            model, result = self.worker.infer([InferenceItem(item.request_id, item.sentiment.text)])
        except InvalidInput:
            return pb.PredictBatchResponse(
                model=request.model, version=request.version, schema_revision=REVISION,
                results=[pb.PredictItemResult(
                    request_id=item.request_id,
                    failure=pb.ItemFailure(code=pb.ItemFailure.INVALID_INPUT),
                )],
            )
        except WorkerUnavailable:
            context.abort(grpc.StatusCode.UNAVAILABLE, "The worker is not ready.")
        except WorkerOverloaded:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "All worker slots are busy.")
        except Exception as error:
            LOGGER.error("inference_failed request_id=%s type=%s", item.request_id, type(error).__name__)
            context.abort(grpc.StatusCode.INTERNAL, "Inference failed.")

        prediction = result.predictions[0]
        timing = result.timing_ms
        for phase in ("preprocess", "inference", "postprocess"):
            self.phases.labels(phase).observe(getattr(timing, phase) / 1_000)
        if not context.is_active():
            context.abort(grpc.StatusCode.CANCELLED, "The caller is no longer waiting.")
        return pb.PredictBatchResponse(
            model=model.model, version=model.version, schema_revision=REVISION,
            results=[pb.PredictItemResult(
                request_id=prediction.request_id,
                sentiment=pb.SentimentPrediction(
                    label=prediction.label, confidence=prediction.confidence, truncated=prediction.truncated,
                ),
            )],
            timing=pb.Timings(
                preprocess_ms=timing.preprocess, inference_ms=timing.inference, postprocess_ms=timing.postprocess,
            ),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--manifest", type=Path, default=Path("fixtures/sentiment/manifest.json"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=50051)
    parser.add_argument("--metrics-port", type=int, default=9091)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--concurrency", type=int, default=1)
    args = parser.parse_args()
    if args.bundle is None or not 1 <= args.threads <= 32 or not 1 <= args.concurrency <= 32:
        parser.error("Provide --bundle and set --threads and --concurrency between 1 and 32.")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    worker = Worker(args.concurrency)
    registry = CollectorRegistry()
    Gauge("relay_worker_active", "Admitted inference calls still executing.", registry=registry).set_function(
        lambda: worker.status()["active"]
    )
    Gauge("relay_worker_startup_seconds", "Time spent loading and warming the model.", registry=registry).set_function(
        lambda: (worker.status()["startup_ms"] or 0) / 1_000
    )
    Gauge("relay_worker_ready", "Whether the model accepts inference.", registry=registry).set_function(
        lambda: int(worker.status()["state"] == "ready")
    )

    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    health_service = health.HealthServicer()
    health_service.set(SERVICE, health_pb2.HealthCheckResponse.NOT_SERVING)
    health_service.set("", health_pb2.HealthCheckResponse.NOT_SERVING)

    def load() -> SentimentModel:
        manifest = load_manifest(args.manifest)
        if (manifest["model"], manifest["version"]) != MODEL_VERSION:
            raise ValueError("The baseline must load sentiment/v1.")
        return SentimentModel(args.bundle, manifest, args.threads)

    def warm() -> None:
        worker.warm(load)
        if worker.status()["state"] == "ready":
            for name in ("", SERVICE):
                health_service.set(name, health_pb2.HealthCheckResponse.SERVING)

    with futures.ThreadPoolExecutor(max_workers=args.concurrency + 4) as pool:
        server = grpc.server(
            pool, maximum_concurrent_rpcs=args.concurrency + 4,
            options=(("grpc.max_receive_message_length", MESSAGE_LIMIT), ("grpc.max_send_message_length", MESSAGE_LIMIT)),
        )
        rpc.add_InferenceServicer_to_server(InferenceService(worker, registry), server)
        health_pb2_grpc.add_HealthServicer_to_server(health_service, server)
        server.add_insecure_port(f"{args.host}:{args.port}")
        metrics, _ = start_http_server(args.metrics_port, addr=args.host, registry=registry)
        loader = Thread(target=warm, name="relay-warmup")
        server.start()
        loader.start()
        try:
            stop.wait()
        finally:
            worker.drain()
            health_service.enter_graceful_shutdown()
            server.stop(grace=5).wait()
            loader.join()
            metrics.shutdown()
            metrics.server_close()


if __name__ == "__main__":
    main()
