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
from dashboard.services.model import (
    build_prediction_features,
    load_local_model_metadata,
    predict_observation,
)
from dashboard.services.monitoring import (
    EdgeAPIError,
    edge_api_health,
    load_mlflow_run,
    load_model_info,
    predict_with_edge_api,
)
from irrigation_edge_ai.modeling import ModelingError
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

    def test_rejects_duplicate_daily_weather_dates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weather.csv"
            row = {
                "date": "2025-01-01",
                "temperature_mean_c": 18,
                "precipitation_sum_mm": 1,
                "relative_humidity_mean_pct": 60,
                "et0_fao_mm": 2,
            }
            write_weather_csv(path, [row, row])

            with self.assertRaisesRegex(ValueError, "dates dupliquées"):
                load_historical_data(path)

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
        self.assertEqual(len(result.weather_observations), 1)

    def test_postgres_weather_and_sensors_stay_in_separate_frames(self):
        class FakeResult:
            def __init__(self, rows):
                self.rows = rows

            def mappings(self):
                return self

            def all(self):
                return self.rows

        class FakeConnection:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, query):
                if "weather_measurements" in str(query):
                    return FakeResult(
                        [
                            {
                                "observation_date": date(2025, 1, 1),
                                "measurements": {
                                    "temperature_mean_c": 18,
                                    "precipitation_sum_mm": 1,
                                    "relative_humidity_mean_pct": 60,
                                    "et0_fao_mm": 2,
                                },
                                "latitude": 30.25,
                                "longitude": -9.5,
                                "source": "Open-Meteo",
                                "model": "ERA5",
                                "collection_mode": "historical",
                                "missing_variables": [],
                            }
                        ]
                    )
                return FakeResult(
                    [
                        {
                            "parcel": "test",
                            "sensor_id": 7,
                            "timestamp_utc": pd.Timestamp(
                                "2025-01-01T12:00:00Z"
                            ),
                            "soil_moisture_pct": 40,
                            "air_temperature_c": 19,
                            "relative_humidity_pct": 55,
                            "simulated": True,
                        }
                    ]
                )

        class FakeEngine:
            def connect(self):
                return FakeConnection()

            def dispose(self):
                pass

        result = load_dashboard_data(
            Path("unused.csv"),
            environ={
                "POSTGRES_USER": "demo",
                "POSTGRES_PASSWORD": "demo",
                "POSTGRES_DB": "demo",
            },
            engine_factory=lambda _url: FakeEngine(),
        )

        self.assertEqual(len(result.weather_observations), 1)
        self.assertEqual(len(result.sensor_measurements), 1)
        self.assertEqual(
            result.weather_observations.iloc[0]["record_type"],
            "weather",
        )
        self.assertEqual(
            result.sensor_measurements.iloc[0]["record_type"],
            "sensor",
        )
        self.assertEqual(
            result.sensor_measurements.iloc[0]["air_temperature_c"],
            19,
        )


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

    def test_local_model_metadata_comes_from_the_loaded_artifact(self):
        artifact = {
            "schema_version": 2,
            "feature_names": list(FEATURE_COLUMNS),
            "model": type("FakeModel", (), {"predict": lambda self, _x: [0]})(),
            "model_name": "random_forest",
            "target": "net_irrigation_proxy_mm_day",
            "target_status": "agronomic proxy",
            "source_sha256": "a" * 64,
            "seed": 42,
        }
        with patch("joblib.load", return_value=artifact):
            metadata, error = load_local_model_metadata(Path("model.joblib"))

        self.assertIsNone(error)
        self.assertEqual(metadata["model_version"], "local-aaaaaaaaaaaa-42")
        self.assertEqual(metadata["source"], "local_training")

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

    def test_prediction_features_require_unique_complete_weather_window(self):
        start = date(2025, 1, 1)
        observations = pd.DataFrame(
            [
                {
                    "date": pd.Timestamp(start + timedelta(days=index), tz="UTC"),
                    "parcel": "test",
                    "temperature_mean_c": 18,
                    "precipitation_sum_mm": 1,
                    "relative_humidity_mean_pct": 60,
                    "et0_fao_mm": 2,
                    "record_type": "weather",
                }
                for index in range(8)
            ]
        )
        issue_date = start + timedelta(days=7)

        features = build_prediction_features(
            observations,
            parcel="test",
            issue_date=issue_date,
        )
        self.assertEqual(tuple(features), FEATURE_COLUMNS)

        with self.assertRaisesRegex(ModelingError, "dates absentes"):
            build_prediction_features(
                observations.iloc[:-1],
                parcel="test",
                issue_date=issue_date,
            )
        duplicated = pd.concat([observations, observations.iloc[[0]]])
        with self.assertRaisesRegex(ModelingError, "dates dupliquées"):
            build_prediction_features(
                duplicated,
                parcel="test",
                issue_date=issue_date,
            )

    def test_prediction_rejects_sensor_rows_and_missing_weather_values(self):
        start = date(2025, 1, 1)
        observations = pd.DataFrame(
            [
                {
                    "date": pd.Timestamp(start + timedelta(days=index), tz="UTC"),
                    "parcel": "test",
                    "temperature_mean_c": 18,
                    "precipitation_sum_mm": 1,
                    "relative_humidity_mean_pct": 60,
                    "et0_fao_mm": 2,
                    "record_type": "sensor",
                }
                for index in range(8)
            ]
        )
        issue_date = start + timedelta(days=7)

        with self.assertRaisesRegex(ModelingError, "Aucune observation météo"):
            build_prediction_features(
                observations,
                parcel="test",
                issue_date=issue_date,
            )

        observations["record_type"] = "weather"
        observations.loc[0, "temperature_mean_c"] = None
        with self.assertRaisesRegex(ModelingError, "absente ou invalide"):
            build_prediction_features(
                observations,
                parcel="test",
                issue_date=issue_date,
            )


class DashboardAPITests(unittest.TestCase):
    class FakeResponse:
        status = 200

        def __init__(self, payload):
            self.payload = json.dumps(payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self.payload

    def test_edge_health_requires_a_ready_versioned_model(self):
        with patch(
            "dashboard.services.monitoring.urlopen",
            return_value=self.FakeResponse(
                {"status": "ready", "model_version": "local-test"}
            ),
        ) as open_url:
            available, message, payload = edge_api_health("http://edge:8000")

        self.assertTrue(available)
        self.assertEqual(message, "Disponible")
        self.assertEqual(payload["model_version"], "local-test")
        self.assertEqual(open_url.call_args.args[0], "http://edge:8000/health")

    def test_edge_predict_validates_returned_model_contract(self):
        payload = {
            "algorithm": "random_forest",
            "prediction_mm_day": 1.25,
            "unit": "mm/jour",
            "horizon_days": 1,
            "model_version": "local-test",
            "source": "local_training",
            "target": "net_irrigation_proxy_mm_day",
            "target_status": "agronomic proxy",
        }
        with patch(
            "dashboard.services.monitoring.urlopen",
            return_value=self.FakeResponse(payload),
        ) as open_url:
            result = predict_with_edge_api(
                {"feature": 1},
                "http://edge:8000",
            )

        self.assertEqual(result["prediction_mm_day"], 1.25)
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, "http://edge:8000/predict")
        self.assertEqual(json.loads(request.data), {"feature": 1})

        payload["unit"] = "mm"
        with patch(
            "dashboard.services.monitoring.urlopen",
            return_value=self.FakeResponse(payload),
        ):
            with self.assertRaisesRegex(EdgeAPIError, "unité ou l'horizon"):
                predict_with_edge_api({"feature": 1}, "http://edge:8000")
        payload["unit"] = "mm/jour"
        payload["horizon_days"] = True
        with patch(
            "dashboard.services.monitoring.urlopen",
            return_value=self.FakeResponse(payload),
        ):
            with self.assertRaisesRegex(EdgeAPIError, "unité ou l'horizon"):
                predict_with_edge_api({"feature": 1}, "http://edge:8000")

    def test_mlflow_run_details_use_values_returned_by_the_client(self):
        run = type(
            "Run",
            (),
            {
                "info": type(
                    "RunInfo",
                    (),
                    {
                        "run_id": "run-123",
                        "status": "FINISHED",
                        "start_time": 1_767_000_000_000,
                        "experiment_id": "experiment-1",
                    },
                )(),
                "data": type(
                    "RunData",
                    (),
                    {
                        "metrics": {"mae_mm_day": 0.12, "rmse_mm_day": 0.34},
                        "params": {"seed": "42"},
                    },
                )(),
            },
        )()
        experiment = type("Experiment", (), {"name": "Irrigation"})()
        with patch("mlflow.tracking.MlflowClient") as client_type:
            client_type.return_value.get_run.return_value = run
            client_type.return_value.get_experiment.return_value = experiment
            details, error = load_mlflow_run("http://mlflow:5000", "run-123")

        self.assertIsNone(error)
        self.assertEqual(details["run_id"], "run-123")
        self.assertEqual(details["experiment_name"], "Irrigation")
        self.assertEqual(details["metrics"]["mae_mm_day"], 0.12)


if __name__ == "__main__":
    unittest.main()
