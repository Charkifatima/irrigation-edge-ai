import csv
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy.exc import OperationalError

from dashboard.services.data import (
    load_dashboard_data,
    load_historical_data,
    quality_summary,
)
from dashboard.services.model import predict_observation
from dashboard.services.monitoring import load_model_info
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS


def write_weather_csv(path: Path, rows: list[dict[str, object]]) -> None:
    columns = [
        "date",
        "temperature_mean_c",
        "precipitation_sum_mm",
        "relative_humidity_mean_pct",
        "et0_fao_mm",
    ]
    with path.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


class DashboardDataTests(unittest.TestCase):
    def test_loads_historical_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weather.csv"
            write_weather_csv(
                path,
                [{
                    "date": "2025-01-01",
                    "temperature_mean_c": 18,
                    "precipitation_sum_mm": 1,
                    "relative_humidity_mean_pct": 60,
                    "et0_fao_mm": 2,
                }],
            )

            observations = load_historical_data(path)

        self.assertEqual(len(observations), 1)
        self.assertIn("Aït Melloul", observations.iloc[0]["parcel"])
        self.assertEqual(observations.iloc[0]["precipitation_sum_mm"], 1)

    def test_empty_csv_and_empty_quality_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.csv"
            write_weather_csv(path, [])
            observations = load_historical_data(path)

        self.assertTrue(observations.empty)
        self.assertEqual(
            quality_summary(observations)["valid_observations"],
            0,
        )

    def test_quality_counts_missing_values_and_abnormal_rows(self):
        observations = pd.DataFrame(
            [
                {
                    "date": pd.Timestamp("2025-01-01", tz="UTC"),
                    "parcel": "test",
                    "temperature_mean_c": 20,
                    "precipitation_sum_mm": None,
                    "relative_humidity_mean_pct": 50,
                    "et0_fao_mm": 2,
                    "soil_moisture_pct": None,
                    "source": "historique",
                    "record_type": "weather",
                    "simulated": None,
                },
                {
                    "date": pd.Timestamp("2025-01-02", tz="UTC"),
                    "parcel": "test",
                    "temperature_mean_c": 20,
                    "precipitation_sum_mm": 0,
                    "relative_humidity_mean_pct": 120,
                    "et0_fao_mm": 2,
                    "soil_moisture_pct": None,
                    "source": "historique",
                    "record_type": "weather",
                    "simulated": None,
                },
            ]
        )

        result = quality_summary(observations)

        self.assertEqual(result["observations"], 2)
        self.assertEqual(result["missing_values"], 1)
        self.assertEqual(result["anomalous_observations"], 1)
        self.assertEqual(result["valid_observations"], 1)

    def test_quality_uses_sensor_specific_expected_values(self):
        observations = pd.DataFrame(
            [
                {
                    "date": pd.Timestamp("2025-01-01", tz="UTC"),
                    "parcel": "test",
                    "temperature_mean_c": 20,
                    "precipitation_sum_mm": None,
                    "relative_humidity_mean_pct": 50,
                    "et0_fao_mm": None,
                    "soil_moisture_pct": 40,
                    "source": "Capteur simulé",
                    "record_type": "sensor",
                    "simulated": True,
                }
            ]
        )

        result = quality_summary(observations)

        self.assertEqual(result["missing_values"], 0)
        self.assertEqual(result["measured_cells"], 3)

    def test_database_error_is_reported_and_csv_is_used(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weather.csv"
            write_weather_csv(
                path,
                [{
                    "date": "2025-01-01",
                    "temperature_mean_c": 18,
                    "precipitation_sum_mm": 1,
                    "relative_humidity_mean_pct": 60,
                    "et0_fao_mm": 2,
                }],
            )

            def failing_engine(_url):
                raise OperationalError("connect", {}, OSError("offline"))

            result = load_dashboard_data(
                path,
                environ={
                    "POSTGRES_USER": "demo",
                    "POSTGRES_PASSWORD": "demo",
                    "POSTGRES_DB": "demo",
                },
                engine_factory=failing_engine,
            )

        self.assertEqual(result.postgres_status, "Indisponible")
        self.assertIn("offline", result.postgres_error)
        self.assertIn("CSV historique", result.source)
        self.assertEqual(len(result.observations), 1)


class DashboardModelTests(unittest.TestCase):
    def test_loads_recorded_model_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run_metrics.json"
            path.write_text(
                json.dumps({"selected_model": "random_forest"}),
                encoding="utf-8",
            )
            result = load_model_info(path)

        self.assertEqual(result.metadata["selected_model"], "random_forest")
        self.assertIsNone(result.error)

    def test_missing_model_metadata_is_explicit(self):
        result = load_model_info(Path("/not/a/model/report.json"))

        self.assertIsNone(result.metadata)
        self.assertIsNotNone(result.error)

    def test_prediction_uses_trained_artifact_and_returns_contract(self):
        class FakeModel:
            def predict(self, features):
                self.features = features
                return [2.5]

        fake_model = FakeModel()
        artifact = {
            "schema_version": 2,
            "feature_names": list(FEATURE_COLUMNS),
            "model": fake_model,
            "model_name": "random_forest",
            "target": "net_irrigation_proxy_mm_day",
            "target_status": "agronomic proxy; not measured field irrigation",
        }
        start = date(2025, 1, 1)
        rows = [
            {
                "date": (start + timedelta(days=index)).isoformat(),
                "temperature_mean_c": 18 + index,
                "precipitation_sum_mm": 1,
                "relative_humidity_mean_pct": 60,
                "et0_fao_mm": 2,
            }
            for index in range(8)
        ]
        observations = pd.DataFrame(
            [
                {
                    **row,
                    "date": pd.Timestamp(row["date"], tz="UTC"),
                    "parcel": "test",
                }
                for row in rows
            ]
        )

        with patch("joblib.load", return_value=artifact):
            result = predict_observation(
                observations,
                parcel="test",
                issue_date=start + timedelta(days=7),
                model_path=Path("selected_model.joblib"),
            )

        self.assertEqual(result["prediction_mm_day"], 2.5)
        self.assertEqual(result["unit"], "mm/jour")
        self.assertEqual(result["horizon_days"], 1)
        self.assertEqual(result["date"], "2025-01-09")
        self.assertEqual(result["target"], artifact["target"])
        self.assertEqual(len(fake_model.features[0]), len(FEATURE_COLUMNS))


if __name__ == "__main__":
    unittest.main()
