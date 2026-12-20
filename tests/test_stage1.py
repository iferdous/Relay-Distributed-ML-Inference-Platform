import hashlib
import json
import unittest
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "sentiment"
MAX_BODY_BYTES = 16_384


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class StageOneContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_json(ROOT / "api" / "openapi.json")
        cls.schemas = cls.api["components"]["schemas"]
        cls.predict = cls.api["paths"]["/v1/models/{model}/predict"]["post"]
        cls.manifest = load_json(FIXTURES / "manifest.json")

    def test_prediction_schemas_and_error_examples(self):
        for schema in self.schemas.values():
            Draft202012Validator.check_schema(schema)

        body = self.predict["requestBody"]["content"]["application/json"]
        self.assertEqual(body["schema"]["$ref"], "#/components/schemas/SentimentRequest")
        responses = self.predict["responses"]
        self.assertEqual(
            set(responses), {"200", "400", "401", "404", "413", "429", "500", "503", "504"}
        )
        success = responses["200"]["content"]["application/json"]
        validator = Draft202012Validator({"components": self.api["components"], **success["schema"]})
        base = {"request_id": "probe", "version": "v1"}
        sentiment = {"label": "positive", "confidence": 1}
        embedding = {"embedding": [1.0] + [0.0] * 383, "dimensions": 384}
        validator.validate({**base, "model": "sentiment", "prediction": sentiment})
        validator.validate({**base, "model": "embedding", "prediction": embedding})
        self.assertFalse(validator.is_valid({**base, "model": "sentiment", "prediction": embedding}))
        self.assertFalse(validator.is_valid({**base, "model": "embedding", "prediction": sentiment}))
        documented_errors = set()
        for status, response in responses.items():
            if status == "200":
                continue
            with self.subTest(status=status):
                media = response["content"]["application/json"]
                schema = {"components": self.api["components"], **media["schema"]}
                Draft202012Validator(schema).validate(media["example"])
                documented_errors.add(media["example"]["code"])
        self.assertEqual(documented_errors, set(self.schemas["ErrorResponse"]["properties"]["code"]["enum"]))

    def test_contract_cases_cover_input_boundaries(self):
        validator = Draft202012Validator(self.schemas["SentimentRequest"])
        response_validator = Draft202012Validator(self.schemas["SentimentResponse"])
        cases = load_json(FIXTURES / "contract-cases.json")
        self.assertEqual(len({case["id"] for case in cases}), len(cases))
        self.assertEqual({case["status"] for case in cases}, {200, 400, 413})
        for case in cases:
            with self.subTest(case=case["id"]):
                body = case["body"].copy()
                text = body.get("text")
                if isinstance(text, dict):
                    body["text"] = text["repeat"] * text["count"]
                size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
                status = 413 if size > MAX_BODY_BYTES else 200 if validator.is_valid(body) else 400
                self.assertEqual(status, case["status"])
                if "expected_label" in case:
                    response_validator.validate({
                        "request_id": case["id"],
                        "model": self.manifest["model"],
                        "version": self.manifest["version"],
                        "prediction": {"label": case["expected_label"], "confidence": 1},
                    })

    def test_replay_is_pinned_and_all_inputs_are_valid(self):
        validator = Draft202012Validator(self.schemas["SentimentRequest"])
        replay = self.manifest["replay"]
        corpus = load_json(FIXTURES / replay["path"])
        self.assertEqual(len({sample["id"] for sample in corpus}), len(corpus))
        self.assertEqual(Counter(sample["bucket"] for sample in corpus), replay["proportions"])
        self.assertGreaterEqual(replay["order_seed"], 0)
        for sample in corpus:
            with self.subTest(sample=sample["id"]):
                validator.validate({"text": sample["text"]})

        for name, expected in self.manifest["fixture_sha256"].items():
            self.assertEqual(hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest(), expected)

    def test_model_provenance_and_workload_match_contract(self):
        self.assertRegex(self.manifest["source"]["revision"], r"^[0-9a-f]{40}$")
        self.assertTrue(self.manifest["source"]["license"])
        for digest in self.manifest["artifacts"].values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

        workload = load_json(ROOT / "benchmarks" / "workload.json")
        thresholds = workload["thresholds"]
        self.assertEqual(workload["model"], self.manifest["model"])
        label_schema = self.schemas["SentimentResponse"]["properties"]["prediction"]["properties"]["label"]
        self.assertEqual(label_schema["enum"], self.manifest["runtime"]["labels"])
        self.assertLess(thresholds["p95_ms"], thresholds["request_deadline_ms"])
        self.assertLess(thresholds["request_deadline_ms"], thresholds["client_timeout_ms"])
        self.assertGreater(thresholds["success_rate"], 0)
        self.assertLessEqual(thresholds["success_rate"], 1)
        self.assertEqual(workload["trace"][0]["target"], workload["generator"]["trace_start_rate"])
        self.assertEqual(workload["trace"][-1]["target"], workload["generator"]["steady_rate_per_second"])
