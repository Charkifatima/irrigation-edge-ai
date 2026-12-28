from pathlib import Path
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

import pandas as pd

from irrigation_edge_ai.tmg43_orchestration import (
    quality_gate,
    run_training,
    validate_dataset,
)


class TMG43OrchestrationTests(unittest.TestCase):
    def test_validate_dataset_contract_and_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weather.csv"
            frame = pd.DataFrame(
                {
                    "date": [
                        (pd.Timestamp("2025-01-01") + timedelta(days=offset)).date()
                        for offset in range(100)
                    ],
                    "temperature_mean_c": [10.0] * 100,
                    "temperature_max_c": [15.0] * 100,
                    "temperature_min_c": [5.0] * 100,
                    "precipitation_sum_mm": [0.0] * 100,
                }
            )
            frame.to_csv(path, index=False)
            result = validate_dataset(path)

        self.assertEqual(result["rows"], 100)
        self.assertEqual(len(result["sha256"]), 64)

    def test_quality_gate_blocks_selected_model_above_threshold(self):
        result = quality_gate(
            {
                "selected_model": "linear_regression",
                "validation_metrics": {
                    "linear_regression": {
                        "mae_mm_day": 5.1,
                        "rmse_mm_day": 4.0,
                    }
                },
            },
            max_mae_mm_day=5.0,
            max_rmse_mm_day=6.0,
        )
        self.assertFalse(result["passed"])

    def test_quality_gate_accepts_selected_model(self):
        result = quality_gate(
            {
                "selected_model": "linear_regression",
                "validation_metrics": {
                    "linear_regression": {
                        "mae_mm_day": 1.0,
                        "rmse_mm_day": 2.0,
                    }
                },
            },
            max_mae_mm_day=5.0,
            max_rmse_mm_day=6.0,
        )
        self.assertTrue(result["passed"])

    def test_failed_gate_does_not_attempt_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "weather.csv"
            frame = pd.DataFrame(
                {
                    "date": [
                        (pd.Timestamp("2025-01-01") + timedelta(days=offset)).date()
                        for offset in range(100)
                    ],
                    "temperature_mean_c": [10.0] * 100,
                    "temperature_max_c": [15.0] * 100,
                    "temperature_min_c": [5.0] * 100,
                    "precipitation_sum_mm": [0.0] * 100,
                }
            )
            frame.to_csv(dataset, index=False)
            metrics = {
                "selected_model": "linear_regression",
                "validation_metrics": {
                    "linear_regression": {
                        "mae_mm_day": 5.1,
                        "rmse_mm_day": 4.0,
                    }
                },
            }
            with patch(
                "irrigation_edge_ai.tmg43_orchestration.modeling.train",
                return_value=metrics,
            ):
                report = run_training(
                    dataset,
                    root / "models",
                    root / "preprocessing",
                )

        self.assertEqual(report["promotion"], "blocked_quality_gate")
        self.assertFalse(report["quality_gate"]["passed"])


if __name__ == "__main__":
    unittest.main()
