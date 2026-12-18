import os
import unittest
from pathlib import Path

from worker.bundle import load_manifest
from worker.encoding import InvalidInput
from worker.inference import InferenceItem, SentimentModel


@unittest.skipUnless(os.environ.get("RELAY_MODEL_DIR"), "Set RELAY_MODEL_DIR to the verified ONNX bundle.")
class RealModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = load_manifest(Path("fixtures/sentiment/manifest.json"))
        cls.model = SentimentModel(Path(os.environ["RELAY_MODEL_DIR"]), manifest, 2)

    def test_dynamic_batch_matches_single_predictions_by_id(self):
        items = [
            InferenceItem("pos", "I love this product. It works perfectly and the service was excellent."),
            InferenceItem("neg", "This product is terrible. It broke immediately and I regret buying it."),
        ]
        batch = self.model.infer(items).predictions
        self.assertEqual([item.request_id for item in batch], ["pos", "neg"])
        self.assertEqual([item.label for item in batch], ["positive", "negative"])
        for item, prediction in zip(items, batch, strict=True):
            single = self.model.infer([item]).predictions[0]
            self.assertEqual(prediction.label, single.label)
            self.assertAlmostEqual(prediction.confidence, single.confidence, delta=1e-5)

    def test_token_boundary_padding_and_truncation(self):
        encoded, flags = self.model.encoder.encode(["the " * 126, "the " * 127, "short"])
        self.assertEqual(encoded["input_ids"].shape, (3, 128))
        self.assertEqual(encoded["attention_mask"].sum(axis=1).tolist(), [128, 128, 3])
        self.assertEqual(flags, [False, True, False])

    def test_bad_input_and_duplicate_ids_are_rejected(self):
        for items in (
            [InferenceItem("blank", " \t")],
            [InferenceItem("long", "a" * 4097)],
            [InferenceItem("surrogate", "\ud800")],
            [InferenceItem("same", "left"), InferenceItem("same", "right")],
            [],
        ):
            with self.subTest(items=len(items)), self.assertRaises(InvalidInput):
                self.model.infer(items)
