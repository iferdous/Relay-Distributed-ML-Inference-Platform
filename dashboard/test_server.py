import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server import Console, ThreadingHTTPServer, finite, telemetry


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        Console.cache.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Console)
        self.server.gateway_port = 18080
        self.server.prom_port = 19090
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def test_trials_include_repeat_and_error_data(self):
        with urlopen(self.base + "/api/trials") as response:
            rows = json.load(response)
        self.assertEqual(len([r for r in rows if r["group"] == "Routing"]), 16)
        self.assertTrue(any(r["goodput"] < r["success"] for r in rows))

    def test_scaling_contains_matched_phases(self):
        with urlopen(self.base + "/api/scaling") as response:
            data = json.load(response)
        self.assertEqual(set(data["fixed"]["phases"]), set(data["dynamic"]["phases"]))
        self.assertEqual(data["fixed"]["issued"], data["dynamic"]["issued"])

    def test_foreign_origin_and_unknown_action(self):
        for request, status in [
            (
                Request(
                    self.base + "/api/models",
                    headers={"Origin": "http://other.invalid"},
                ),
                403,
            ),
            (Request(self.base + "/api/delete", data=b"{}"), 404),
        ]:
            with self.assertRaises(HTTPError) as error:
                urlopen(request)
            self.assertEqual(error.exception.code, status)

    @patch("server.read_json", return_value=(429, {"error": "overloaded"}))
    def test_prediction_preserves_gateway_status(self, upstream):
        request = Request(
            self.base + "/api/predict/embedding",
            data=b'{"text":"test"}',
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as error:
            urlopen(request)
        self.assertEqual(error.exception.code, 429)
        upstream.assert_called_once_with(
            "http://127.0.0.1:18080/v1/models/embedding/predict", request.data
        )

    @patch("server.telemetry", side_effect=OSError)
    def test_missing_prometheus_is_unavailable(self, _):
        with self.assertRaises(HTTPError) as error:
            urlopen(self.base + "/api/live")
        self.assertEqual(error.exception.code, 503)

    @patch("server.read_json")
    def test_idle_and_missing_values(self, source):
        source.side_effect = [
            (
                200,
                {
                    "status": "success",
                    "data": {
                        "result": [{"metric": {"series": "p95"}, "value": [1, "NaN"]}]
                    },
                },
            ),
            (200, {"status": "success", "data": {"result": []}}),
        ]
        result = telemetry(19090)
        self.assertEqual(result["history"], [])
        self.assertIsNone(result["samples"][0]["value"])
        self.assertEqual(finite("0"), 0)
