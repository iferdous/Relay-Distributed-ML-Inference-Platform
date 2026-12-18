"""Warm the worker, bound admission, and preserve admitted work during drain."""

import logging
from threading import Lock
from time import perf_counter
from typing import Callable

from .inference import BatchResult, InferenceItem, SentimentModel

LOGGER = logging.getLogger("relay.worker")


class WorkerUnavailable(Exception):
    """The worker has not warmed or has started draining."""


class WorkerOverloaded(Exception):
    """All execution slots are occupied."""


class Worker:
    def __init__(self, concurrency: int):
        if concurrency < 1:
            raise ValueError("Concurrency must be positive.")
        self.concurrency = concurrency
        self._lock = Lock()
        self._state = "starting"
        self._active = 0
        self._model: SentimentModel | None = None
        self._startup_ms: float | None = None

    def warm(self, load: Callable[[], SentimentModel]) -> None:
        started = perf_counter()
        try:
            model = load()
            load_ms = (perf_counter() - started) * 1_000
            model.infer([InferenceItem("warmup", "The setup was straightforward and the service was excellent.")])
        except Exception as error:
            with self._lock:
                if self._state == "starting":
                    self._state = "failed"
            reason = str(error).splitlines()[0] if isinstance(error, ValueError) and str(error) else type(error).__name__
            LOGGER.error("startup_failed reason=%s", reason)
            return

        with self._lock:
            if self._state != "starting":
                return
            self._model = model
            self._startup_ms = (perf_counter() - started) * 1_000
            self._state = "ready"
        LOGGER.info(
            "ready model=%s version=%s digest=%s threads=%d slots=%d load_ms=%.2f startup_ms=%.2f",
            model.model, model.version, model.digest[:12], model.threads, self.concurrency,
            load_ms, self._startup_ms,
        )

    def status(self) -> dict:
        with self._lock:
            return {
                "state": self._state, "active": self._active, "capacity": self.concurrency,
                "startup_ms": self._startup_ms,
            }

    def drain(self) -> None:
        with self._lock:
            self._state = "draining"

    def infer(self, items: list[InferenceItem]) -> tuple[SentimentModel, BatchResult]:
        with self._lock:
            if self._state != "ready" or self._model is None:
                raise WorkerUnavailable
            if self._active >= self.concurrency:
                raise WorkerOverloaded
            model = self._model
            self._active += 1
        try:
            return model, model.infer(items)
        finally:
            with self._lock:
                self._active -= 1
