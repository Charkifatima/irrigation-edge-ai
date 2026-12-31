"""Streamlit integration tests using the tracked weather snapshot."""

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

try:
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None

from irrigation_edge_ai.modeling import _feature_unit
from irrigation_edge_ai.temporal_preprocessing import sha256_file
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS


ROOT = Path(__file__).resolve().parent.parent
DATASET_PATH = ROOT / "datasets/tmg14/weather_2021_2025.csv"
APP_PATH = ROOT / "dashboard/app.py"


def _test_metadata() -> dict:
    """Synthetic training metadata for tests, pointing to the real historical CSV."""
    return {
        "selected_model": "random_forest",
        "seed": 42,
        "feature_schema_version": 2,
        "feature_schema": [
            {
                "name": feature,
                "type": "category" if feature == "season" else "number",
                "unit": _feature_unit(feature),
            }
            for feature in FEATURE_COLUMNS
        ],
        "feature_generation": {
            "horizon_days": 1,
            "availability_delay_days": 0,
        },
        "input": {
            "path": "datasets/tmg14/weather_2021_2025.csv",
            "origin": "datasets/tmg14/weather_2021_2025.csv",
            "sha256": sha256_file(DATASET_PATH),
            "rows": 1826,
            "date_start": "2021-01-01",
            "date_end": "2025-12-31",
        },
        "splits": {
            "bounds": {"train": ["2021-01-01", "2023-12-31"]},
            "rows": {"train": 1094},
        },
        "validation_metrics": {
            "random_forest": {"mae_mm_day": 0.123, "rmse_mm_day": 0.456},
        },
        "mlflow": {"runs": {"random_forest": {"run_id": "synthetic-test-run"}}},
    }


@unittest.skipUnless(
    AppTest is not None and DATASET_PATH.is_file(),
    "La cible dashboard et le snapshot historique sont nécessaires.",
)
class DashboardDriftTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.metadata_path = Path(directory.name) / "run_metrics.json"
        patches = [
            patch.dict(
                os.environ,
                {
                    "HISTORICAL_DATA_PATH": str(DATASET_PATH),
                    "MODEL_METADATA_PATH": str(self.metadata_path),
                    "EDGE_API_URL": "",
                    "POSTGRES_USER": "",
                    "POSTGRES_PASSWORD": "",
                    "POSTGRES_DB": "",
                },
            ),
            patch(
                "dashboard.services.model.load_local_model_metadata",
                return_value=(None, "artefact absent (test)"),
            ),
            patch(
                "dashboard.services.monitoring.mlflow_health",
                return_value=(False, "MLflow hors ligne (test)"),
            ),
            patch(
                "dashboard.services.monitoring.load_mlflow_run",
                side_effect=AssertionError("Le run MLflow ne doit pas être consulté hors ligne."),
            ),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _open_monitoring(self) -> AppTest:
        app = AppTest.from_file(APP_PATH, default_timeout=30).run()
        app.sidebar.radio[0].set_value("Model Monitoring").run()
        self.assertEqual(len(app.exception), 0)
        return app

    def test_renders_real_weather_drift_and_configurable_window(self):
        self.metadata_path.write_text(json.dumps(_test_metadata()), encoding="utf-8")
        app = self._open_monitoring()
        self.assertEqual(app.selectbox(key="drift_source").value, "historical")
        self.assertEqual(len(app.dataframe), 1)
        scores = app.dataframe[0].value
        self.assertEqual(len(scores), 20)
        self.assertTrue(scores["PSI"].notna().all())
        self.assertTrue(scores["PSI"].ge(0).all())
        self.assertEqual(set(scores["Comparaison (valides)"]), {30})
        self.assertIn("temperature_mean_c_lag_0d", scores["Variable"].tolist())
        text = " ".join(element.value for element in [*app.markdown, *app.caption])
        self.assertIn("2021-01-01 → 2023-12-30", text)
        self.assertIn("1094 observations", text)
        self.assertIn("2025-12-02 → 2025-12-31", text)
        self.assertIn("local-" + sha256_file(DATASET_PATH)[:12] + "-42", text)
        self.assertIn("saisonnalité", text)
        self.assertIn("Seuils PSI", text)
        self.assertEqual(len(app.get("plotly_chart")), 1)
        metrics = {metric.label: metric.value for metric in app.metric}
        self.assertEqual(metrics["MAE de validation (mm/jour)"], "0.1230")
        self.assertEqual(metrics["RMSE de validation (mm/jour)"], "0.4560")

        app.number_input(key="drift_window_days").set_value(60)
        app.date_input(key="drift_end_date").set_value(date(2024, 6, 30))
        app.run()
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(set(app.dataframe[0].value["Comparaison (valides)"]), {60})

        app.selectbox(key="drift_source").select("postgres").run()
        self.assertEqual(len(app.exception), 0)
        self.assertTrue(any("Suivi de dérive : Non disponible" in item.value for item in app.info))
        if app.dataframe:
            self.assertTrue(app.dataframe[0].value["PSI"].isna().all())
        self.assertEqual(len(app.get("plotly_chart")), 0)

    def test_missing_reference_and_weather_do_not_block_monitoring(self):
        os.environ["HISTORICAL_DATA_PATH"] = str(self.metadata_path.with_name("absent.csv"))
        app = self._open_monitoring()
        messages = [item.value for item in app.info]
        self.assertTrue(any("Métadonnées modèle : Non disponible" in item for item in messages))
        self.assertTrue(any("Suivi de dérive : Non disponible" in item for item in messages))
        self.assertEqual(len(app.dataframe), 0)

    def test_reference_drift_is_explicit_when_edge_version_differs(self):
        self.metadata_path.write_text(json.dumps(_test_metadata()), encoding="utf-8")
        app = AppTest.from_file(APP_PATH, default_timeout=30).run()
        with (
            patch.dict(os.environ, {"EDGE_API_URL": "http://edge-test.invalid"}),
            patch(
                "dashboard.services.monitoring.edge_api_health",
                return_value=(True, "Disponible", {"model_version": "registry-test-version"}),
            ),
        ):
            app.sidebar.radio[0].set_value("Model Monitoring").run()

        self.assertEqual(len(app.exception), 0)
        self.assertTrue(
            any(
                "Le suivi de dérive du modèle actif (registry-test-version) est non disponible"
                in item.value
                for item in app.warning
            )
        )
        self.assertEqual(len(app.dataframe[0].value), 20)


if __name__ == "__main__":
    unittest.main()
