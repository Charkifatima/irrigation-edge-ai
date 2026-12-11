import unittest
from datetime import date

from irrigation_edge_ai.model_evaluation import (
    EvaluationError,
    _group_metrics,
    proxy_persistence_predictions,
    regression_metrics,
)


class ModelEvaluationTests(unittest.TestCase):
    def test_metrics_are_mae_rmse_and_signed_bias(self):
        metrics = regression_metrics([1.0, 3.0], [2.0, 1.0])

        self.assertEqual(metrics["n"], 2)
        self.assertEqual(metrics["mae_mm_day"], 1.5)
        self.assertAlmostEqual(metrics["rmse_mm_day"], 1.58113883)
        self.assertEqual(metrics["bias_mm_day"], -0.5)

    def test_metrics_reject_misaligned_or_empty_predictions(self):
        with self.assertRaises(EvaluationError):
            regression_metrics([], [])
        with self.assertRaises(EvaluationError):
            regression_metrics([1.0], [1.0, 2.0])

    def test_persistence_stays_within_issue_target_proxy_mapping(self):
        all_rows = [
            {
                "issue_date": date(2025, 6, 4),
                "target_date": date(2025, 6, 5),
                "net_irrigation_proxy_mm_day": 4.25,
            },
            {
                "issue_date": date(2025, 6, 5),
                "target_date": date(2025, 6, 6),
                "net_irrigation_proxy_mm_day": 4.50,
            },
        ]
        test_rows = [all_rows[1]]

        self.assertEqual(
            proxy_persistence_predictions(test_rows, all_rows),
            [4.25],
        )

    def test_persistence_rejects_missing_issue_date_observation(self):
        test_rows = [{"issue_date": date(2025, 6, 6)}]
        all_rows = [
            {
                "target_date": date(2025, 6, 5),
                "net_irrigation_proxy_mm_day": 4.25,
            }
        ]

        with self.assertRaisesRegex(EvaluationError, "2025-06-06"):
            proxy_persistence_predictions(test_rows, all_rows)

    def test_group_metrics_preserve_effective_counts(self):
        grouped = _group_metrics(
            [1.0, 1.0, 3.0],
            [1.5, 0.5, 2.0],
            ["janvier", "janvier", "février"],
        )

        self.assertEqual(grouped["janvier"]["n"], 2)
        self.assertEqual(grouped["janvier"]["mae_mm_day"], 0.5)
        self.assertEqual(grouped["février"]["n"], 1)
        self.assertEqual(grouped["février"]["bias_mm_day"], -1.0)


if __name__ == "__main__":
    unittest.main()
