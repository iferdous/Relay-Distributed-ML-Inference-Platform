"""Run the pinned MiniLM encoder with masked mean pooling and unit normalization."""

from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import numpy as np
import onnxruntime as ort

from .bundle import MODEL_FILE, verify_bundle
from .encoding import InvalidInput, SentimentEncoder
from .inference import BatchResult, InferenceItem, ModelContractError, Timings

DIMENSIONS = 384


@dataclass(frozen=True)
class EmbeddingPrediction:
    request_id: str
    values: list[float]
    truncated: bool


class EmbeddingModel:
    def __init__(self, bundle: Path, manifest: dict, threads: int):
        verify_bundle(bundle, manifest)
        self.model = manifest["model"]
        self.version = manifest["version"]
        self.digest = manifest["artifacts"][MODEL_FILE]
        self.threads = threads
        runtime = manifest["runtime"]
        if (self.model != "embedding" or runtime["provider"] != "CPUExecutionProvider"
                or runtime["precision"] != "fp32" or runtime["output"]["dimensions"] != DIMENSIONS):
            raise ModelContractError("Unexpected embedding model metadata.")
        self.encoder = SentimentEncoder(bundle, runtime)
        options = ort.SessionOptions()
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(
            str(bundle / MODEL_FILE), sess_options=options, providers=["CPUExecutionProvider"]
        )
        inputs = self.session.get_inputs()
        outputs = self.session.get_outputs()
        if ({item.name: item.type for item in inputs} != {
                "input_ids": "tensor(int64)", "attention_mask": "tensor(int64)", "token_type_ids": "tensor(int64)",
            } or any(len(item.shape) != 2 or isinstance(item.shape[0], int)
                     or isinstance(item.shape[1], int) and item.shape[1] != self.encoder.max_length for item in inputs)
                or len(outputs) != 1 or outputs[0].name != "last_hidden_state"
                or outputs[0].type != "tensor(float)" or len(outputs[0].shape) != 3
                or outputs[0].shape[-1] != DIMENSIONS):
            raise ModelContractError("Unexpected MiniLM ONNX graph contract.")

    def infer(self, items: list[InferenceItem]) -> BatchResult:
        started = perf_counter()
        ids = [item.request_id for item in items]
        if any(not request_id for request_id in ids) or len(set(ids)) != len(ids):
            raise InvalidInput("Batch request IDs must be nonempty and unique.")
        tensors, truncated = self.encoder.encode([item.text for item in items])
        tensors["token_type_ids"] = np.zeros_like(tensors["input_ids"])
        preprocessed = perf_counter()
        (hidden,) = self.session.run(["last_hidden_state"], tensors)
        inferred = perf_counter()
        if hidden.shape != (len(items), self.encoder.max_length, DIMENSIONS) or not np.isfinite(hidden).all():
            raise ModelContractError("Invalid MiniLM hidden state.")
        mask = tensors["attention_mask"][..., None]
        pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or np.any(norms <= 0):
            raise ModelContractError("Cannot normalize a zero or nonfinite embedding.")
        predictions = [
            EmbeddingPrediction(request_id, values.tolist(), was_truncated)
            for request_id, values, was_truncated in zip(ids, pooled / norms, truncated, strict=True)
        ]
        return BatchResult(predictions, Timings(
            preprocess=(preprocessed - started) * 1000, inference=(inferred - preprocessed) * 1000,
            postprocess=(perf_counter() - inferred) * 1000,
        ))
