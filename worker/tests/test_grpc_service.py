import unittest

import grpc
from prometheus_client import CollectorRegistry
from relay.v1 import inference_pb2 as pb

from worker.grpc_service import InferenceService
from worker.inference import BatchResult, Prediction, Timings


class Abort(Exception):
    pass


class Context:
    def abort(self, code, details):
        raise Abort(code, details)

    def is_active(self):
        return True


class FakeWorker:
    model = "sentiment"
    version = "v1"

    def infer(self, items):
        return self, BatchResult(
            [Prediction(items[0].request_id, "positive", 0.9, False)], Timings(0.1, 3.0, 0.04)
        )


class GRPCServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = InferenceService(FakeWorker(), CollectorRegistry())
        self.request = pb.PredictBatchRequest(
            model="sentiment", version="v1", schema_revision=1,
            items=[pb.PredictItem(request_id="request-1", sentiment=pb.SentimentInput(text="Good."))],
        )

    def test_single_prediction_retains_identity_and_timings(self):
        result = self.service.PredictBatch(self.request, Context())
        self.assertEqual((result.model, result.version, result.schema_revision), ("sentiment", "v1", 1))
        self.assertEqual(result.results[0].request_id, "request-1")
        self.assertEqual(result.results[0].sentiment.label, "positive")
        self.assertEqual(result.timing.inference_ms, 3.0)

    def test_wrong_version_invalid_revision_and_multiple_items_are_refused(self):
        for update in (
            {"version": "v2"},
            {"schema_revision": 2},
            {"items": [self.request.items[0], self.request.items[0]]},
        ):
            request = pb.PredictBatchRequest()
            request.CopyFrom(self.request)
            if "items" in update:
                request.items.extend(update["items"])
            else:
                for name, value in update.items():
                    setattr(request, name, value)
            with self.subTest(update=update), self.assertRaises(Abort) as status:
                self.service.PredictBatch(request, Context())
            self.assertEqual(status.exception.args[0], grpc.StatusCode.INVALID_ARGUMENT)
