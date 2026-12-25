import unittest

from audit_stage10 import priced, recovery


class StageTenAuditTest(unittest.TestCase):
    def test_price_model_uses_matching_horizon_and_timely_denominator(self):
        rates = {
            "whole_node": {
                "monthly_usd": 730,
                "normalization_hours": 730,
                "node_count": 1,
            },
            "worker_only": {
                "vcpu": 2,
                "memory_gb": 4,
                "per_vcpu_second_usd": 0.0001,
                "per_gb_second_usd": 0.00001,
            },
        }
        fixed = priced({"duration_s": 100, "timely": 100}, rates, 400)
        dynamic = priced({"duration_s": 100, "timely": 80}, rates, 200)
        self.assertEqual(fixed["whole_node_usd"], dynamic["whole_node_usd"])
        self.assertAlmostEqual(
            dynamic["allocated_workers_usd"], fixed["allocated_workers_usd"] / 2
        )
        self.assertAlmostEqual(
            dynamic["whole_node_usd_per_million"] / fixed["whole_node_usd_per_million"],
            1.25,
        )
        self.assertIsNone(
            priced({"duration_s": 100, "timely": 0}, rates, 200)[
                "whole_node_usd_per_million"
            ]
        )

    def test_recovery_requires_two_consecutive_healthy_windows(self):
        spec = {
            "recovery_bucket_s": 5,
            "recovery_buckets": 2,
            "recovery_min_requests_per_bucket": 16,
        }
        times = [second + tick * 0.25 for second in range(25) for tick in range(4)]
        part = {
            "outcomes": [(t, int(t >= 4)) for t in times],
            "latency": [(t, 50 if t >= 4 else 400) for t in times],
        }
        self.assertEqual(recovery(part, 0, 25, spec), 14)
        self.assertIsNone(recovery(part, 0, 12, spec))


if __name__ == "__main__":
    unittest.main()
