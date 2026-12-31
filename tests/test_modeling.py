import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import joblib
import numpy as np
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import Pipeline

from irrigation_edge_ai.temporal_preprocessing import (
    FEATURE_SCHEMA_VERSION,
    build_preprocessor,
)
from irrigation_edge_ai.modeling import (
    ModelingError,
    TARGET,
    _persistence_predictions,
    _raw_feature_matrix,
    predict,
)
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS


class ModelingTests(unittest.TestCase):
    def test_persistence_uses_proxy_for_issue_date_across_split_boundary(self):
        all_rows = [
            {
                "issue_date": date(2023, 12, 30),
                "target_date": date(2023, 12, 31),
                TARGET: 0.0,
            },
            {
                "issue_date": date(2023, 12, 31),
                "target_date": date(2024, 1, 1),
                TARGET: 0.0,
            },
            {
                "issue_date": date(2024, 1, 1),
                "target_date": date(2024, 1, 2),
                TARGET: 0.35,
            },
        ]
        validation = all_rows[2:]

        self.assertEqual(_persistence_predictions(validation, all_rows), [0.0])

    def test_raw_feature_matrix_preserves_categorical_season(self):
        feature_row = {name: 1.0 for name in FEATURE_COLUMNS}
        feature_row["season"] = "été"

        matrix = _raw_feature_matrix([feature_row], FEATURE_COLUMNS)

        self.assertEqual(matrix.shape, (1, len(FEATURE_COLUMNS)))
        self.assertEqual(matrix[0, FEATURE_COLUMNS.index("season")], "été")

    def test_model_artifact_load_contract_and_reproducible_prediction(self):
        numeric_names = [name for name in FEATURE_COLUMNS if name != "season"]
        raw_rows = np.array(
            [
                [float(index)] * len(numeric_names) + ["hiver"]
                for index in range(1, 5)
            ],
            dtype=object,
        )
        targets = np.array([1.0, 2.0, 3.0, 4.0])
        model = Pipeline(
            [
                ("preprocessing", build_preprocessor(FEATURE_COLUMNS)),
                ("regressor", LinearRegression()),
            ]
        )
        model.fit(raw_rows, targets)
        feature_row = {name: 1.0 for name in FEATURE_COLUMNS}
        feature_row["season"] = "hiver"

        with TemporaryDirectory() as directory:
            model_path = Path(directory) / "selected_model.joblib"
            joblib.dump(
                {
                    "model": model,
                    "model_name": "linear_regression",
                    "feature_names": FEATURE_COLUMNS,
                    "schema_version": FEATURE_SCHEMA_VERSION,
                    "target": TARGET,
                    "target_status": "agronomic proxy; not measured field irrigation",
                },
                model_path,
            )
            input_path = Path(directory) / "weather.csv"
            input_path.touch()
            with (
                patch(
                    "irrigation_edge_ai.modeling.load_weather_dataset",
                    return_value=[{"date": date(2025, 6, 4)}],
                ),
                patch(
                    "irrigation_edge_ai.modeling.build_weather_features",
                    return_value=[
                        {
                            **feature_row,
                            "issue_date": date(2025, 6, 4),
                            "target_date": date(2025, 6, 5),
                            "weather_cutoff_date": date(2025, 6, 4),
                            "horizon_days": 1,
                        }
                    ],
                ),
            ):
                first = predict(input_path, model_path, date(2025, 6, 5))
                second = predict(input_path, model_path, date(2025, 6, 5))

        self.assertEqual(
            first["prediction_mm_day"],
            second["prediction_mm_day"],
        )
        self.assertEqual(first["issue_date"], "2025-06-04")

    def test_model_artifact_rejects_incompatible_input_contract(self):
        with TemporaryDirectory() as directory:
            model_path = Path(directory) / "selected_model.joblib"
            joblib.dump(
                {
                    "model": object(),
                    "model_name": "invalid",
                    "feature_names": ("wrong",),
                    "schema_version": FEATURE_SCHEMA_VERSION,
                    "target": TARGET,
                    "target_status": "agronomic proxy; not measured field irrigation",
                },
                model_path,
            )
            input_path = Path(directory) / "weather.csv"
            input_path.touch()
            with (
                patch(
                    "irrigation_edge_ai.modeling.load_weather_dataset",
                    return_value=[{"date": date(2025, 6, 4)}],
                ),
                self.assertRaisesRegex(ModelingError, "Schéma d'entrées"),
            ):
                predict(input_path, model_path, date(2025, 6, 5))


if __name__ == "__main__":
    unittest.main()
