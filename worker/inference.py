"""Execute one pinned sentiment model with ONNX Runtime on CPU."""

import json
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import numpy as np
import onnxruntime as ort

from .bundle import MODEL_FILE, verify_bundle
from .encoding import InvalidInput, SentimentEncoder


@dataclass(frozen=True)
class InferenceItem:
    request_id: str
    text: str


@dataclass(frozen=True)
class Prediction:
    request_id: str
    label: str
    confidence: float
    truncated: bool


@dataclass(frozen=True)
class Timings:
    preprocess: float
    inference: float
    postprocess: float


@dataclass(frozen=True)
class BatchResult:
    predictions: list[Prediction]
    timing_ms: Timings


class ModelContractError(ValueError):
    """The model's metadata or output differs from the trusted contract."""


class SentimentModel:
    def __init__(self, bundle: Path, manifest: dict, threads: int):
        verify_bundle(bundle, manifest)
        self.model = manifest["model"]
        self.version = manifest["version"]
        self.digest = manifest["artifacts"][MODEL_FILE]
        self.threads = threads
        runtime = manifest["runtime"]
        self.output = runtime["output"]
        self.labels = runtime["labels"]
        config = json.loads((bundle / "config.json").read_text())
        if (
            self.model != "sentiment"
            or runtime["provider"] != "CPUExecutionProvider"
            or runtime["precision"] != "fp32"
            or self.labels != ["negative", "positive"]
            or [config["id2label"][str(index)].lower() for index in range(2)] != self.labels
            or self.output["classes"] != len(self.labels)
        ):
            raise ModelContractError("Unexpected sentiment model metadata.")
        self.encoder = SentimentEncoder(bundle, runtime)
        options = ort.SessionOptions()
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(
            str(bundle / MODEL_FILE), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self._verify_graph(runtime)

    def _verify_graph(self, runtime: dict) -> None:
        inputs = self.session.get_inputs()
        outputs = self.session.get_outputs()
        if {item.name: item.type for item in inputs} != runtime["inputs"] or any(
            len(item.shape) != 2 or isinstance(item.shape[0], int)
            or isinstance(item.shape[1], int) and item.shape[1] != self.encoder.max_length
            for item in inputs
        ):
            raise ModelContractError("Unexpected ONNX input names, types, or dimensions.")
        if len(outputs) != 1:
            raise ModelContractError("The sentiment model must have exactly one output.")
        output = outputs[0]
        if (
            output.name != self.output["name"]
            or output.type != self.output["type"]
            or len(output.shape) != 2
            or isinstance(output.shape[0], int)
            or output.shape[1] != self.output["classes"]
        ):
            raise ModelContractError("Unexpected ONNX output name, type, or dimensions.")

    def infer(self, items: list[InferenceItem]) -> BatchResult:
        started = perf_counter()
        ids = [item.request_id for item in items]
        if any(not request_id for request_id in ids) or len(set(ids)) != len(ids):
            raise InvalidInput("Batch request IDs must be nonempty and unique.")
        tensors, truncated = self.encoder.encode([item.text for item in items])
        preprocessed = perf_counter()
        (logits,) = self.session.run([self.output["name"]], tensors)
        inferred = perf_counter()
        if logits.shape != (len(items), len(self.labels)) or not np.isfinite(logits).all():
            raise ModelContractError("ONNX output has an invalid shape or nonfinite scores.")
        shifted = logits.astype(np.float64) - logits.max(axis=1, keepdims=True)
        scores = np.exp(shifted)
        probabilities = scores / scores.sum(axis=1, keepdims=True)
        winners = probabilities.argmax(axis=1)
        predictions = [
            Prediction(request_id, self.labels[winner], float(probabilities[index, winner]), truncated[index])
            for index, (request_id, winner) in enumerate(zip(ids, winners, strict=True))
        ]
        return BatchResult(predictions, Timings(
            preprocess=(preprocessed - started) * 1_000,
            inference=(inferred - preprocessed) * 1_000,
            postprocess=(perf_counter() - inferred) * 1_000,
        ))
