"""Tests for real-training MLflow tracking and its offline fallback."""

from datetime import date
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from irrigation_edge_ai import experiment_tracking


def _training_metadata() -> dict[str, object]:
    return {
        "seed": 42,
        "runtime": {"python": "3.11.0"},
        "versions": {"scikit_learn": "1.4.0"},
        "git_commit": "abc123",
        "input": {
            "path": "datasets/weather.csv",
            "origin": "datasets/tmg14/weather_2021_2025.csv",
            "sha256": "deadbeef",
        },
        "splits": {
            "bounds": {
                "train": ["2021-01-01", "2023-12-31"],
                "validation": ["2024-01-01", "2024-12-31"],
                "test": ["2025-01-01", "2025-12-31"],
            },
            "rows": {"train": 1094, "validation": 365, "test_reserved": 364},
        },
        "proxy": {
            "type": "agronomic_proxy",
            "version": "TMGROUP-18",
        },
        "feature_schema_version": 2,
        "model_parameters": {
            "linear_regression": {"fit_intercept": True},
            "random_forest": {"n_estimators": 100, "random_state": 42},
            "gradient_boosting": {"n_estimators": 80, "random_state": 42},
        },
        "validation_metrics": {
            "linear_regression": {
                "mae_mm_day": 0.1,
                "rmse_mm_day": 0.2,
                "fit_seconds": 0.3,
                "predict_seconds": 0.04,
            },
            "random_forest": {
                "mae_mm_day": 0.2,
                "rmse_mm_day": 0.3,
                "fit_seconds": 1.3,
                "predict_seconds": 0.14,
            },
            "gradient_boosting": {
                "mae_mm_day": 0.3,
                "rmse_mm_day": 0.4,
                "fit_seconds": 2.3,
                "predict_seconds": 0.24,
            },
        },
        "selected_model": "random_forest",
        "feature_schema": [{"name": "feature_a"}, {"name": "feature_b"}],
    }


def _write_artifacts(root: Path) -> tuple[Path, Path]:
    output_dir = root / "models"
    preprocessing_dir = root / "preprocessing"
    output_dir.mkdir()
    preprocessing_dir.mkdir()
    for name in (
        "run_metrics.json",
        "validation_predictions.csv",
        "validation_report.md",
        "selected_model.joblib",
    ):
        (output_dir / name).write_text("artifact", encoding="utf-8")
    for name in (
        "dataset_metadata.json",
        "variable_schema.json",
        "temporal_bounds.json",
        "partition_counts.json",
        "preprocessing_pipeline.joblib",
    ):
        (preprocessing_dir / name).write_text("artifact", encoding="utf-8")
    (preprocessing_dir / "dataset_metadata.json").write_text(
        json.dumps({"feature_schema_version": 2}),
        encoding="utf-8",
    )
    (preprocessing_dir / "variable_schema.json").write_text(
        json.dumps({"feature_names": ["feature_a", "feature_b"], "schema_version": 2}),
        encoding="utf-8",
    )
    return output_dir, preprocessing_dir


class FakeMlflowClient:
    def __init__(self) -> None:
        self.created_runs: list[dict[str, object]] = []
        self.params: dict[str, dict[str, str]] = {}
        self.metrics: dict[str, dict[str, float]] = {}
        self.artifacts: dict[str, list[tuple[str, str]]] = {}
        self.terminated: dict[str, str] = {}

    def get_experiment_by_name(self, name: str) -> None:
        return None

    def create_experiment(self, name: str) -> str:
        self.experiment_name = name
        return "experiment-1"

    def create_run(
        self, experiment_id: str, *, tags: dict[str, str]
    ) -> SimpleNamespace:
        run_id = f"run-{len(self.created_runs) + 1}"
        self.created_runs.append({"run_id": run_id, "tags": tags})
        self.params[run_id] = {}
        self.metrics[run_id] = {}
        self.artifacts[run_id] = []
        return SimpleNamespace(info=SimpleNamespace(run_id=run_id))

    def log_param(self, run_id: str, key: str, value: str) -> None:
        self.params[run_id][key] = value

    def log_metric(self, run_id: str, key: str, value: float) -> None:
        self.metrics[run_id][key] = value

    def log_artifact(
        self, run_id: str, local_path: str, artifact_path: str | None = None
    ) -> None:
        self.artifacts[run_id].append((Path(local_path).name, artifact_path or ""))

    def set_terminated(self, run_id: str, status: str) -> None:
        self.terminated[run_id] = status


class ExperimentTrackingTests(unittest.TestCase):
    def test_logs_each_trained_model_and_the_selected_model_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output_dir, preprocessing_dir = _write_artifacts(Path(temporary))
            client = FakeMlflowClient()
            result = experiment_tracking.log_training_runs(
                _training_metadata(),
                output_dir,
                preprocessing_dir,
                "http://tracking.test:5001",
                client_factory=lambda uri: client,
            )
            schema = json.loads(
                (preprocessing_dir / "variable_schema.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(result["status"], "logged")
        self.assertEqual(schema["feature_names"], ["feature_a", "feature_b"])
        self.assertEqual(schema["schema_version"], 2)
        self.assertEqual(len(client.created_runs), 3)
        self.assertEqual(client.experiment_name, experiment_tracking.EXPERIMENT_NAME)
        for run in client.created_runs:
            run_id = run["run_id"]
            self.assertEqual(client.terminated[run_id], "FINISHED")
            self.assertEqual(client.params[run_id]["seed"], "42")
            self.assertEqual(client.params[run_id]["git_commit"], "abc123")
            self.assertEqual(client.params[run_id]["dataset_sha256"], "deadbeef")
            self.assertEqual(
                client.params[run_id]["dataset_origin"],
                "datasets/tmg14/weather_2021_2025.csv",
            )
            self.assertEqual(client.params[run_id]["train_rows"], "1094")
            self.assertEqual(client.params[run_id]["test_rows"], "364")
            self.assertEqual(client.params[run_id]["proxy_version"], "TMGROUP-18")
            self.assertEqual(client.params[run_id]["feature_schema_version"], "2")
            self.assertEqual(client.params[run_id]["feature_order_0"], "feature_a")
            self.assertEqual(client.params[run_id]["feature_order_1"], "feature_b")
            self.assertIn("mae_mm_day", client.metrics[run_id])
            self.assertIn("rmse_mm_day", client.metrics[run_id])
            self.assertIn("fit_seconds", client.metrics[run_id])
            self.assertIn("predict_seconds", client.metrics[run_id])
            logged_files = {name for name, _ in client.artifacts[run_id]}
            self.assertIn("run_metrics.json", logged_files)
            self.assertIn("validation_predictions.csv", logged_files)
            self.assertIn("validation_report.md", logged_files)
            self.assertIn("dataset_metadata.json", logged_files)
            self.assertIn("variable_schema.json", logged_files)
        selected_run_id = result["runs"]["random_forest"]["run_id"]
        self.assertIn(
            ("selected_model.joblib", "model"),
            client.artifacts[selected_run_id],
        )
        self.assertNotIn(
            ("selected_model.joblib", "model"),
            client.artifacts[result["runs"]["linear_regression"]["run_id"]],
        )
        self.assertEqual(
            client.params[selected_run_id]["model.n_estimators"],
            "100",
        )

    def test_missing_mlflow_client_writes_complete_local_json_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output_dir, preprocessing_dir = _write_artifacts(Path(temporary))
            with patch.object(experiment_tracking, "_client_factory", return_value=None):
                result = experiment_tracking.log_training_runs(
                    _training_metadata(), output_dir, preprocessing_dir
                )

            self.assertEqual(result["status"], "offline")
            selected_record_path = Path(
                result["runs"]["random_forest"]["fallback_json"]
            )
            record = json.loads(selected_record_path.read_text(encoding="utf-8"))
            self.assertEqual(record["status"], "offline")
            self.assertEqual(record["parameters"]["seed"], "42")
            self.assertEqual(record["parameters"]["dataset_sha256"], "deadbeef")
            self.assertEqual(record["metrics"]["mae_mm_day"], 0.2)
            self.assertEqual(record["metadata"]["proxy"]["version"], "TMGROUP-18")
            self.assertEqual(
                record["metadata"]["feature_schema"],
                [{"name": "feature_a"}, {"name": "feature_b"}],
            )
            self.assertIn(
                "selected_model.joblib",
                {artifact["file_name"] for artifact in record["artifacts"]},
            )

    def test_connection_error_falls_back_without_raising(self) -> None:
        class OfflineClient(FakeMlflowClient):
            def get_experiment_by_name(self, name: str) -> None:
                raise ConnectionError("server unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            output_dir, preprocessing_dir = _write_artifacts(Path(temporary))
            result = experiment_tracking.log_training_runs(
                _training_metadata(),
                output_dir,
                preprocessing_dir,
                client_factory=lambda uri: OfflineClient(),
            )

            self.assertEqual(result["status"], "offline")
            for run in result["runs"].values():
                record = json.loads(
                    Path(run["fallback_json"]).read_text(encoding="utf-8")
                )
                self.assertIn("server unavailable", record["error"])


@unittest.skipUnless(
    os.environ.get("RUN_MLFLOW_INTEGRATION") == "1",
    "définir RUN_MLFLOW_INTEGRATION=1 avec serveur MLflow, dataset et dépendances ML",
)
class ExperimentTrackingIntegrationTests(unittest.TestCase):
    def test_real_training_creates_three_mlflow_runs(self) -> None:
        from joblib import load
        from mlflow.tracking import MlflowClient

        from irrigation_edge_ai.modeling import DEFAULT_INPUT, predict, train

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tracking_uri = os.environ.get(
                "MLFLOW_TRACKING_URI",
                experiment_tracking.DEFAULT_TRACKING_URI,
            )
            result = train(
                DEFAULT_INPUT,
                root / "models",
                tracking_uri=tracking_uri,
                preprocessing_dir=root / "preprocessing",
            )
            client = MlflowClient(tracking_uri=tracking_uri)
            for run in result["mlflow"]["runs"].values():
                remote = client.get_run(run["run_id"])
                self.assertEqual(remote.info.status, "FINISHED")
                self.assertEqual(
                    remote.data.tags["run_type"],
                    "real-model-training",
                )
                self.assertIn("mae_mm_day", remote.data.metrics)
                self.assertIn("rmse_mm_day", remote.data.metrics)
                metrics_path = client.download_artifacts(
                    run["run_id"],
                    "reports/run_metrics.json",
                    dst_path=str(root / "downloaded"),
                )
                self.assertTrue(Path(metrics_path).is_file())

            selected_run = result["mlflow"]["runs"][result["selected_model"]]
            model_path = client.download_artifacts(
                selected_run["run_id"],
                "model/selected_model.joblib",
                dst_path=str(root / "downloaded"),
            )
            model_artifact = load(model_path)
            self.assertEqual(
                model_artifact["model_name"],
                result["selected_model"],
            )
            self.assertEqual(
                model_artifact["schema_version"],
                result["feature_schema_version"],
            )
            prediction = predict(
                DEFAULT_INPUT,
                Path(model_path),
                date(2025, 6, 5),
            )
            self.assertGreaterEqual(prediction["prediction_mm_day"], 0)

        self.assertEqual(result["mlflow"]["status"], "logged")
        self.assertEqual(
            set(result["mlflow"]["runs"]),
            set(experiment_tracking.MODEL_NAMES),
        )
        self.assertTrue(
            all(
                run["run_id"]
                for run in result["mlflow"]["runs"].values()
            )
        )


if __name__ == "__main__":
    unittest.main()
