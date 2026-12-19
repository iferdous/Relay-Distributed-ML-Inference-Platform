"""Private gRPC transport for the Relay inference worker."""

import argparse
import logging
import signal
from concurrent import futures
from pathlib import Path
from threading import Event, Thread
from time import sleep
from uuid import uuid4

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from prometheus_client import CollectorRegistry, Gauge, Histogram, ProcessCollector, start_http_server

from relay.v1 import inference_pb2 as pb
from relay.v1 import inference_pb2_grpc as rpc

from .bundle import load_manifest
from .embedding import EmbeddingModel
from .encoding import MAX_BATCH_ITEMS, InvalidInput, validate_text
from .inference import InferenceItem, SentimentModel
from .lifecycle import Worker, WorkerOverloaded, WorkerUnavailable

SERVICE = pb.DESCRIPTOR.services_by_name["Inference"].full_name
MODEL_VERSION = ("sentiment", "v1")
REVISION = 1
INPUT_WIDTH = 128
MESSAGE_LIMIT = 576 * 1024
LOGGER = logging.getLogger("relay.worker")


class InferenceService(rpc.InferenceServicer):
    def __init__(self, worker: Worker, registry: CollectorRegistry, max_batch_size: int = 1, contract=MODEL_VERSION):
        self.instance_id = uuid4().hex
        self.worker = worker
        self.model, self.version = contract
        self.max_batch_size = max_batch_size
        self.batch_size = Histogram(
            "relay_worker_batch_size", "Items in executed worker batches.",
            buckets=(1, 2, 3, 4, 6, 8, 12, 16, 24, 32), registry=registry,
        )
        self.phases = Histogram(
            "relay_worker_phase_duration_seconds",
            "Duration of completed worker phases.",
            ["phase"],
            registry=registry,
        )

    def Describe(self, request, context):
        state = self.worker.status()
        readiness = {
            "starting": pb.DescribeResponse.WARMING,
            "ready": pb.DescribeResponse.READY,
            "draining": pb.DescribeResponse.DRAINING,
            "failed": pb.DescribeResponse.FAILED,
        }
        return pb.DescribeResponse(
            instance_id=self.instance_id, readiness=readiness[state["state"]],
            model=self.model, version=self.version, schema_revision=REVISION,
            input_width=INPUT_WIDTH, slots=state["capacity"], max_batch_size=self.max_batch_size,
        )

    def PredictBatch(self, request, context):
        if (request.model, request.version) != (self.model, self.version) or request.schema_revision != REVISION:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Unknown model version or schema revision.")
        if not 1 <= len(request.items) <= self.max_batch_size:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Batch size exceeds the worker's configured limit.")
        request_ids = {item.request_id for item in request.items}
        if len(request_ids) != len(request.items) or any(
            not 1 <= len(item.request_id) <= 128 or item.WhichOneof("input") != self.model
            for item in request.items
        ):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid or duplicate item identity.")
        if not context.is_active():
            context.abort(grpc.StatusCode.CANCELLED, "The caller is no longer waiting.")

        valid = []
        results = {}
        for item in request.items:
            try:
                text = getattr(item, self.model).text
                validate_text(text)
                valid.append(InferenceItem(item.request_id, text))
            except InvalidInput:
                results[item.request_id] = pb.PredictItemResult(
                    request_id=item.request_id,
                    failure=pb.ItemFailure(code=pb.ItemFailure.INVALID_INPUT),
                )
        if not valid:
            return pb.PredictBatchResponse(
                model=request.model, version=request.version, schema_revision=REVISION,
                results=[results[item.request_id] for item in request.items],
            )
        try:
            model, result = self.worker.infer(valid)
        except WorkerUnavailable:
            context.abort(grpc.StatusCode.UNAVAILABLE, "The worker is not ready.")
        except WorkerOverloaded:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "All worker slots are busy.")
        except Exception as error:
            LOGGER.error("inference_failed first_request_id=%s type=%s", valid[0].request_id, type(error).__name__)
            context.abort(grpc.StatusCode.INTERNAL, "Inference failed.")

        self.batch_size.observe(len(valid))
        timing = result.timing_ms
        for prediction in result.predictions:
            if self.model == "embedding":
                outcome = {"embedding": pb.EmbeddingPrediction(values=prediction.values, truncated=prediction.truncated)}
            else:
                outcome = {"sentiment": pb.SentimentPrediction(
                    label=prediction.label, confidence=prediction.confidence, truncated=prediction.truncated,
                )}
            results[prediction.request_id] = pb.PredictItemResult(request_id=prediction.request_id, **outcome)
        for phase in ("preprocess", "inference", "postprocess"):
            self.phases.labels(phase).observe(getattr(timing, phase) / 1_000)
        if not context.is_active():
            context.abort(grpc.StatusCode.CANCELLED, "The caller is no longer waiting.")
        return pb.PredictBatchResponse(
            model=model.model, version=model.version, schema_revision=REVISION,
            results=[results[item.request_id] for item in request.items],
            timing=pb.Timings(
                preprocess_ms=timing.preprocess, inference_ms=timing.inference, postprocess_ms=timing.postprocess,
            ),
        )


def main(model_factory=SentimentModel) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--manifest", type=Path, default=Path("fixtures/sentiment/manifest.json"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=50051)
    parser.add_argument("--metrics-port", type=int, default=9091)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--max-batch-size", type=int, default=1)
    parser.add_argument("--drain-notice-ms", type=int, default=0)
    parser.add_argument("--model", choices=["embedding", "sentiment"], default="sentiment")
    parser.add_argument("--version", default="v1")
    parser.add_argument("--fail-on-load", action="store_true")
    args = parser.parse_args()
    contract = (args.model, args.version)
    if not 0 <= args.drain_notice_ms <= 2_000:
        parser.error("--drain-notice-ms must be between 0 and 2000.")
    if args.bundle is None or not 1 <= args.threads <= 32 or not 1 <= args.concurrency <= 32:
        parser.error("Provide --bundle and set --threads and --concurrency between 1 and 32.")

    if not 1 <= args.max_batch_size <= MAX_BATCH_ITEMS:
        parser.error(f"--max-batch-size must be between 1 and {MAX_BATCH_ITEMS}.")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    worker = Worker(args.concurrency)
    registry = CollectorRegistry()
    ProcessCollector(registry=registry)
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
    load_failed = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    health_service = health.HealthServicer()
    health_service.set(SERVICE, health_pb2.HealthCheckResponse.NOT_SERVING)
    health_service.set("", health_pb2.HealthCheckResponse.NOT_SERVING)
    health_service.set("relay.liveness", health_pb2.HealthCheckResponse.SERVING)

    def load() -> SentimentModel:
        manifest = load_manifest(args.manifest)
        if manifest["model"] != args.model:
            raise ValueError("The model artifact disagrees with its serving adapter.")
        manifest["version"] = args.version
        if manifest["runtime"]["max_sequence_tokens"] != INPUT_WIDTH:
            raise ValueError("The baseline must load a fixed 128-token input shape.")
        factory = EmbeddingModel if args.model == "embedding" else model_factory
        return factory(args.bundle, manifest, args.threads)

    def warm() -> None:
        worker.warm(load)
        if worker.status()["state"] == "ready":
            for name in ("", SERVICE):
                health_service.set(name, health_pb2.HealthCheckResponse.SERVING)
        elif worker.status()["state"] == "failed" and args.fail_on_load:
            load_failed.set()
            stop.set()

    with futures.ThreadPoolExecutor(max_workers=args.concurrency + 4) as pool:
        server = grpc.server(
            pool, maximum_concurrent_rpcs=args.concurrency + 4,
            options=(("grpc.max_receive_message_length", MESSAGE_LIMIT), ("grpc.max_send_message_length", MESSAGE_LIMIT)),
        )
        rpc.add_InferenceServicer_to_server(InferenceService(worker, registry, args.max_batch_size, contract), server)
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
            LOGGER.info("draining active=%d", worker.status()["active"])
            sleep(args.drain_notice_ms / 1000)
            server.stop(grace=5).wait()
            loader.join()
            metrics.shutdown()
            metrics.server_close()
    if load_failed.is_set():
        raise SystemExit(1)


if __name__ == "__main__":
    main()
