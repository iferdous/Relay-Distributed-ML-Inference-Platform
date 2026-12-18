import unittest
from threading import Event, Thread

from worker.inference import InferenceItem
from worker.lifecycle import Worker, WorkerOverloaded, WorkerUnavailable


class FakeModel:
    model, version, digest, threads = "sentiment", "v1", "abc", 2

    def __init__(self):
        self.entered = Event()
        self.release = Event()

    def infer(self, items):
        if items[0].request_id != "warmup":
            self.entered.set()
            if not self.release.wait(3):
                raise TimeoutError("test inference was not released")
        return items


class WorkerTests(unittest.TestCase):
    def test_failed_warmup_is_never_ready(self):
        worker = Worker(1)
        with self.assertRaises(WorkerUnavailable):
            worker.infer([])
        with self.assertLogs("relay.worker", level="ERROR"):
            worker.warm(lambda: self.fail("broken weight file"))
        self.assertEqual(worker.status()["state"], "failed")
        with self.assertRaises(WorkerUnavailable):
            worker.infer([])

    def test_admission_is_bounded_and_drain_preserves_active_work(self):
        worker = Worker(1)
        model = FakeModel()
        worker.warm(lambda: model)
        self.assertEqual(worker.status()["state"], "ready")
        item = InferenceItem("example", "text")
        completed = []
        running = Thread(target=lambda: completed.append(worker.infer([item])))
        running.start()
        try:
            self.assertTrue(model.entered.wait(2))
            self.assertEqual(worker.status()["active"], 1)
            with self.assertRaises(WorkerOverloaded):
                worker.infer([item])
            worker.drain()
            self.assertEqual(worker.status()["state"], "draining")
            with self.assertRaises(WorkerUnavailable):
                worker.infer([item])
        finally:
            model.release.set()
            running.join(4)
        self.assertEqual(completed, [(model, [item])])
        self.assertEqual(worker.status()["active"], 0)
