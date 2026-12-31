import copy
import csv
from datetime import date, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from sqlalchemy.exc import OperationalError

from irrigation_edge_ai.data_drift import DriftConfig
from irrigation_edge_ai.drift_monitoring import (
    REQUESTED_LATITUDE,
    REQUESTED_LONGITUDE,
    TMG14_SHA256,
    WEATHER_DATA_TYPE,
    WEATHER_MODEL,
    WEATHER_SOURCE,
    WEATHER_TIMEZONE,
    build_drift_report,
    main,
)
from irrigation_edge_ai.modeling import _feature_unit
from irrigation_edge_ai.temporal_preprocessing import FEATURE_SCHEMA_VERSION, sha256_file
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS, WEATHER_COLUMNS
from irrigation_edge_ai.weather_validation import EXPECTED_UNITS


def metadata_for(path, train_start, train_end, train_count):
    return {
        "selected_model": "random_forest",
        "seed": 42,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_schema": [
            {
                "name": name,
                "type": "category" if name == "season" else "number",
                "unit": _feature_unit(name),
            }
            for name in FEATURE_COLUMNS
        ],
        "feature_generation": {"horizon_days": 1, "availability_delay_days": 0},
        "input": {"origin": str(path), "sha256": sha256_file(path)},
        "splits": {"bounds": {"train": [train_start, train_end]}, "rows": {"train": train_count}},
    }


class DriftMonitoringTests(unittest.TestCase):
    """Synthetic input and mocked PostgreSQL are used exclusively in these tests."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "synthetic_weather.csv"
        with self.path.open("w", newline="", encoding="utf-8") as destination:
            writer = csv.DictWriter(destination, fieldnames=["date", *WEATHER_COLUMNS])
            writer.writeheader()
            for i in range(90):
                writer.writerow({
                    "date": date(2024, 1, 1) + timedelta(days=i),
                    "temperature_mean_c": 20 + i % 10,
                    "relative_humidity_mean_pct": 60 + i % 10,
                    "precipitation_sum_mm": 0 if i % 3 else 2,
                    "et0_fao_mm": 3 + i % 4,
                })
        self.metadata = metadata_for(self.path, "2024-01-01", "2024-02-19", 49)
        self.environ = {"POSTGRES_USER": "test", "POSTGRES_PASSWORD": "test", "POSTGRES_DB": "test"}

    def report(self, **kwargs):
        return build_drift_report(self.path, self.metadata, as_of=date(2024, 4, 1), **kwargs)

    def test_reference_respects_actual_j_plus_one_training_bounds(self):
        report = self.report(end_date=date(2024, 3, 20))
        self.assertEqual(report.training_end, "2024-02-19")
        self.assertEqual(report.reference_start, "2024-01-01")
        self.assertEqual(report.reference_end, "2024-02-18")
        self.assertEqual(report.reference_count, 49)
        self.assertEqual(report.comparison_start, "2024-02-20")
        self.assertEqual(report.comparison_end, "2024-03-20")
        self.assertEqual(report.comparison_count, 30)
        self.assertEqual(len(report.features), 20)
        self.assertEqual(report.dataset_sha256, self.metadata["input"]["sha256"])
        features = {feature.feature: feature for feature in report.features}
        lag = features["temperature_mean_c_lag_7d"]
        # Warm-up may not borrow the final seven training days.
        self.assertEqual(lag.reference_missing, 7)
        self.assertEqual(lag.comparison_missing, 7)
        self.assertEqual(features["precipitation_sum_mm_7d_sum"].unit, "mm/7_days")
        self.assertEqual(report, self.report(end_date=date(2024, 3, 20)))

    def test_overlapping_and_future_windows_are_unavailable(self):
        cases = [
            (date(2024, 3, 19), "Chevauchement"),
            (date(2024, 4, 1), "futures"),
        ]
        for end_date, reason in cases:
            with self.subTest(end_date=end_date):
                report = self.report(end_date=end_date)
                self.assertEqual(report.status, "UNAVAILABLE")
                self.assertIn(reason, report.reason)
                self.assertFalse(report.features)

    def test_model_reference_must_be_verifiable(self):
        absent = build_drift_report(self.path, None)
        self.assertEqual(absent.status, "UNAVAILABLE")
        self.assertIn("absentes", absent.reason)
        cases = [
            ("input", {"sha256": "invalid"}, "SHA-256"),
            ("feature_schema", [], "Schéma"),
            ("splits", None, "Bornes"),
            ("splits", {"bounds": {"train": ["2024-01-01", "2024-02-19"]}, "rows": {"train": 50}}, "nombre"),
            ("preprocessing_metadata", "invalid", "Métadonnées"),
        ]
        for key, value, reason in cases:
            with self.subTest(key=key, value=value):
                metadata = copy.deepcopy(self.metadata)
                metadata[key] = value
                report = build_drift_report(self.path, metadata)
                self.assertEqual(report.status, "UNAVAILABLE")
                self.assertIn(reason, report.reason)

    def test_preprocessing_bounds_supported_when_splits_missing(self):
        self.metadata["preprocessing_metadata"] = {
            "bounds": self.metadata["splits"]["bounds"],
            "partition_counts": self.metadata["splits"]["rows"],
        }
        self.metadata["splits"] = None
        report = self.report()
        self.assertEqual(report.reference_count, 49)
        self.assertTrue(report.features)

    def test_invalid_duplicate_dates_and_absent_columns_in_snapshots(self):
        original = self.path.read_text(encoding="utf-8")
        lines = original.splitlines()
        cases = (
            (original.replace("2024-01-01", "invalid-date", 1), "date invalide"),
            (original + lines[1] + "\n", "date dupliquée"),
            (original.replace("temperature_mean_c", "other", 1), "Colonnes météo manquantes"),
        )
        for content, reason in cases:
            with self.subTest(reason=reason):
                self.path.write_text(content, encoding="utf-8")
                self.metadata["input"]["sha256"] = sha256_file(self.path)
                report = self.report()
                self.assertEqual(report.status, "UNAVAILABLE")
                self.assertIn(reason, report.reason)

    def synthetic_postgres_row(self, day):
        return {
            "observation_date": day,
            "source": WEATHER_SOURCE,
            "model": WEATHER_MODEL,
            "timezone": WEATHER_TIMEZONE,
            "latitude": REQUESTED_LATITUDE,
            "longitude": REQUESTED_LONGITUDE,
            "collection_mode": "cache_replay",
            "data_type": WEATHER_DATA_TYPE,
            "measurements": {
                "temperature_mean_c": 24., "relative_humidity_mean_pct": 70.,
                "precipitation_sum_mm": 0., "et0_fao_mm": 3.,
                "relative_humidity_hours_missing": 0,
            },
            "units": EXPECTED_UNITS.copy(),
            "missing_variables": [],
        }

    def postgres_report(self, rows):
        engine = MagicMock()
        connection = engine.connect.return_value.__enter__.return_value
        connection.execute.return_value.mappings.return_value.all.return_value = rows
        # The synthetic snapshot has no real-life coordinates; patch only the test identity.
        with patch("irrigation_edge_ai.drift_monitoring.TMG14_SHA256", sha256_file(self.path)):
            report = self.report(
                source="postgres", end_date=date(2024, 3, 20), environ=self.environ,
                engine_factory=MagicMock(return_value=engine),
            )
        engine.dispose.assert_called_once()
        params = connection.execute.call_args.args[1]
        self.assertEqual(params["start_date"], date(2024, 2, 20))
        self.assertEqual(params["end_date"], date(2024, 3, 20))
        return report

    def test_postgres_uses_compatible_weather_and_reports_missing_days_and_values(self):
        rows = [self.synthetic_postgres_row(date(2024, 2, 20) + timedelta(days=i)) for i in range(30) if i != 5]
        rows[4]["measurements"]["temperature_mean_c"] = None
        report = self.postgres_report(rows)
        self.assertEqual(report.comparison_count, 29)
        self.assertEqual(report.comparison_missing_days, 1)
        self.assertIn("cache_replay", report.comparison_source)
        temperature = next(feature for feature in report.features if feature.feature == "temperature_mean_c_lag_0d")
        self.assertEqual(temperature.comparison_count, 28)
        self.assertEqual(temperature.comparison_missing, 1)

    def test_incompatible_postgres_inputs_refused(self):
        row = self.synthetic_postgres_row(date(2024, 2, 20))
        duplicate = self.postgres_report([row, row])
        self.assertIn("dupliquée", duplicate.reason)
        for key, value, reason in (
            ("latitude", 33.57, "incompatibles"),
            ("source", "synthetic sensor", "incompatibles"),
            ("units", {"temperature_mean_c": "°F"}, "Unité"),
            ("observation_date", "invalid", "Date invalide"),
        ):
            with self.subTest(key=key):
                invalid = self.postgres_report([{**row, key: value}])
                self.assertEqual(invalid.status, "UNAVAILABLE")
                self.assertIn(reason, invalid.reason)

    def test_empty_postgres_has_no_fallback_and_no_scores(self):
        report = self.postgres_report([])
        self.assertEqual(report.status, "UNAVAILABLE")
        self.assertIn("Aucune observation", report.reason)
        self.assertIn("PostgreSQL", report.comparison_source)
        self.assertEqual(report.comparison_missing_days, 30)
        self.assertTrue(all(feature.score is None for feature in report.features))

    def test_unknown_snapshot_provenance_blocks_postgres(self):
        factory = MagicMock()
        report = self.report(source="postgres", environ=self.environ, engine_factory=factory)
        self.assertEqual(report.status, "UNAVAILABLE")
        self.assertIn("pas documentés", report.reason)
        factory.assert_not_called()

    def test_postgres_failure_redacts_connection_details(self):
        error = OperationalError("connect", {}, OSError("secret-value"))
        with patch("irrigation_edge_ai.drift_monitoring.TMG14_SHA256", sha256_file(self.path)):
            report = self.report(
                source="postgres", environ=self.environ,
                engine_factory=MagicMock(side_effect=error),
            )
        self.assertEqual(report.status, "UNAVAILABLE")
        self.assertIn("PostgreSQL indisponible", report.reason)
        self.assertNotIn("secret-value", report.reason)

    def test_cli_exports_valid_reproducible_json(self):
        metadata_path = self.path.with_name("metadata.json")
        metadata_path.write_text(json.dumps(self.metadata), encoding="utf-8")
        output = self.path.with_name("report.json")
        with redirect_stdout(io.StringIO()) as stdout:
            code = main([
                "--dataset", str(self.path), "--metadata", str(metadata_path),
                "--end-date", "2024-03-20", "--output", str(output),
            ])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), json.loads(output.read_text(encoding="utf-8")))
        self.assertEqual(json.loads(stdout.getvalue())["reference_count"], 49)

    def test_insufficient_comparison_is_unavailable(self):
        report = self.report(config=DriftConfig(window_days=5), end_date=date(2024, 3, 20))
        self.assertEqual(report.status, "UNAVAILABLE")
        self.assertEqual(report.comparison_count, 5)
        self.assertTrue(all(feature.score is None for feature in report.features))

    def test_tracked_snapshot_replays_actual_training_partition(self):
        path = Path("datasets/tmg14/weather_2021_2025.csv")
        if not path.exists():
            self.skipTest("CSV versionné absent de cette image Docker runtime")
        metadata = metadata_for(path, "2021-01-01", "2023-12-31", 1094)
        report = build_drift_report(path, metadata, end_date=date(2025, 12, 31), as_of=date(2026, 1, 1))
        self.assertEqual(report.dataset_sha256, TMG14_SHA256)
        self.assertEqual(report.reference_count, 1094)
        self.assertEqual(report.reference_end, "2023-12-30")
        self.assertEqual(report.comparison_count, 30)
        self.assertEqual(report.status, "DRIFT")


if __name__ == "__main__":
    unittest.main()
