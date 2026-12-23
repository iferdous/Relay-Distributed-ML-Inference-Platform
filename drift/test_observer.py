import json
import random
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from drift.observer import open_db, seal
from drift.policy import MINIMUM, SCHEMA, WINDOW, divergence, histogram, read_reference


class DriftTest(unittest.TestCase):
    def setUp(self):
        self.reference = read_reference()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "drift.db"
        self.normal = {
            "offered": 72,
            "length": [36, 24, 0, 12],
            "truncation": [72, 0],
            "label": [36, 36],
        }
        self.shifted = {
            "offered": 72,
            "length": [0, 0, 0, 72],
            "truncation": [0, 72],
            "label": [36, 36],
        }

    def sample(self, start, bins, source="pod-a", version="v1"):
        return {
            "schema": SCHEMA,
            "start": start,
            "seconds": WINDOW,
            "boot": source,
            "boot_at_unix_ns": 0,
            "last_loss_window": 0,
            "pending": 0,
            "versions": {version: bins},
        }

    def window(self, start, bins):
        with closing(open_db(self.database)) as con:
            result = seal(con, start, {"a": self.sample(start, bins)}, self.reference)[
                0
            ]
            self.assertEqual(result, seal(con, start, {"a": None}, self.reference)[0])
            return result

    def test_divergence_uses_base_two_and_accepts_zero_bins(self):
        self.assertEqual(divergence([2, 0], [0, 2]), 1)
        self.assertEqual(divergence([2, 0], [10, 0]), 0)
        self.assertAlmostEqual(divergence([1, 1], [2, 0]), 0.31127812445913283)
        self.assertEqual(divergence([1, 1], [2, 0]), divergence([2, 0], [1, 1]))
        with self.assertRaises(ValueError):
            divergence([0, 0], [2, 0])

    def test_restart_replay_and_recovery(self):
        self.assertEqual(self.window(40, self.normal)["state"], "stable")
        self.assertEqual(self.window(60, self.shifted)["state"], "watch")
        firing = self.window(80, self.shifted)
        self.assertEqual(firing["alert"]["features"], ["length", "truncation"])
        self.assertEqual(
            self.window(100, self.shifted)["alert"]["key"], firing["alert"]["key"]
        )
        self.assertIsNotNone(self.window(120, self.normal)["alert"])
        self.assertTrue(self.window(140, self.normal)["recovered"])
        with closing(open_db(self.database)) as con:
            self.assertEqual(
                con.execute("SELECT opened,recovered FROM alerts").fetchall(),
                [(80, 140)],
            )
            self.assertEqual(
                con.execute("SELECT count(*) FROM sources").fetchone(), (6,)
            )

    def test_partial_loss_restart_and_sparse_do_not_alert(self):
        with closing(open_db(self.database)) as con:
            good = self.sample(40, self.shifted)
            for missing in (None, {**good, "boot_at_unix_ns": 41 * 10**9}):
                con.execute("DELETE FROM sealed")
                con.execute("DELETE FROM windows")
                con.execute("DELETE FROM sources")
                con.commit()
                result = seal(con, 40, {"a": good, "b": missing}, self.reference)[0]
                self.assertEqual(result["state"], "unhealthy")
                self.assertIsNone(result["alert"])
        sparse = {
            "offered": 1,
            "length": [0, 0, 0, 1],
            "truncation": [0, 1],
            "label": [0, 1],
        }
        self.assertEqual(self.window(60, sparse)["state"], "insufficient")
        self.assertEqual(
            self.window(80, {**self.shifted, "offered": 100})["state"], "unhealthy"
        )

    def test_no_comparison_across_feature_schemas_or_versions(self):
        with closing(open_db(self.database)) as con:
            rows = seal(
                con,
                40,
                {"a": self.sample(40, self.shifted, version="v2")},
                self.reference,
            )
            self.assertEqual(
                [r["state"] for r in rows], ["insufficient", "unreferenced"]
            )
            self.assertIsNone(rows[1]["reference_id"])
            self.assertIsNone(rows[1]["features"]["length"]["score"])
            drift = self.sample(60, self.shifted)
            drift["schema"] = "other"
            self.assertEqual(
                seal(con, 60, {"a": drift}, self.reference)[0]["state"], "unhealthy"
            )

    def test_gap_invalidates_streak(self):
        self.assertEqual(self.window(40, self.shifted)["state"], "watch")
        self.assertEqual(self.window(80, self.shifted)["state"], "watch")
        with closing(open_db(self.database)) as con, self.assertRaises(ValueError):
            seal(con, 60, {"a": self.sample(60, self.shifted)}, self.reference)

    def test_synthetic_variation_measures_false_alerts(self):
        # Each marginal matches the pinned fixture; this is a synthetic null,
        # separate from the actual gateway replay and reference calibration.
        examples = (
            [(0, 0, i % 2) for i in range(6)]
            + [(1, 0, i % 2) for i in range(4)]
            + [(3, 0, i % 2) for i in range(2)]
        )
        rng = random.Random(1909)
        states = []
        with closing(open_db(self.database)) as con:
            for i in range(120):
                start = (i + 2) * WINDOW
                counts = histogram(rng.choices(examples, k=MINIMUM))
                result = seal(
                    con,
                    start,
                    {"a": self.sample(start, {"offered": MINIMUM, **counts})},
                    self.reference,
                )[0]
                states.append(result["state"])
            self.assertEqual(
                con.execute("SELECT count(*) FROM alerts").fetchone(), (0,)
            )
            print(
                json.dumps(
                    {
                        "null_windows": len(states),
                        "watches": states.count("watch"),
                        "firing": states.count("shifted"),
                    }
                )
            )
