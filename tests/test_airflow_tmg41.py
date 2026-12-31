"""Tests independent of the Airflow metadata database."""

import csv
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from irrigation_edge_ai.airflow_tmg41 import (
    backfill_period,
    batch_available,
    check_completion,
    execute_backfill,
    expected_days,
)


class TMGROUP41IntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = {
            "period_start": "2024-08-06",
            "period_end": "2024-08-08",
            "csv_path": str(self.root / "weather.csv"),
            "metadata_path": str(self.root / "metadata.json"),
        }
        self.days = sorted(expected_days("2024-08-06", "2024-08-08"))
        self.conf = {
            "backfill_start_date": "2024-08-07",
            "backfill_end_date": "2024-08-08",
        }

    def write_cache(self, days):
        (self.root / "metadata.json").write_text("{}")
        (self.root / "response.json").write_text("{}")
        with Path(self.source["csv_path"]).open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["date"])
            writer.writerows([day] for day in days)

    def test_sensor_missing_cache(self):
        self.assertFalse(batch_available(self.source))

    def test_sensor_incomplete_batch(self):
        self.write_cache(self.days[:-1])
        self.assertFalse(batch_available(self.source))

    def test_sensor_recovery_and_complete(self):
        self.write_cache(self.days[:-1])
        self.assertFalse(batch_available(self.source))
        self.write_cache(self.days)
        self.assertTrue(batch_available(self.source))

    def test_sensor_duplicate_is_explicit_error(self):
        self.write_cache(self.days + [self.days[0]])
        with self.assertRaises(ValueError):
            batch_available(self.source)

    def test_parameter_validation(self):
        self.assertIsNone(backfill_period({}, self.source))
        self.assertEqual(
            backfill_period(self.conf, self.source),
            ("2024-08-07", "2024-08-08"),
        )
        with self.assertRaises(ValueError):
            backfill_period({"backfill_start_date": "2024-08-07"}, self.source)
        with self.assertRaises(ValueError):
            backfill_period(
                {**self.conf, "backfill_end_date": "2024-08-09"}, self.source
            )
        with self.assertRaises(ValueError):
            expected_days("2024-01-01", "2024-12-31")

    @patch("irrigation_edge_ai.airflow_tmg41.subprocess.run")
    def test_default_never_calls_postgres_worker(self, run):
        self.assertEqual(execute_backfill(self.source, {}), {"enabled": False})
        run.assert_not_called()

    @patch("irrigation_edge_ai.airflow_tmg41.subprocess.run")
    def test_backfill_result_and_watermark(self, run):
        run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps({
                "complete": True, "expected": 2, "persisted": 2,
                "missing": [], "inserted": 2, "duplicates": 0,
            }), ""
        )
        result = execute_backfill(self.source, self.conf)
        self.assertEqual(result["watermark"], "2024-08-08")
        self.assertEqual(result["persisted"], 2)
        self.assertEqual(run.call_args.kwargs["timeout"], 90)
        self.assertEqual(
            run.call_args.args[0][-3:],
            [self.source["csv_path"], "2024-08-07", "2024-08-08"],
        )

    @patch("irrigation_edge_ai.airflow_tmg41.subprocess.run")
    def test_backfill_rejects_incomplete_worker_result(self, run):
        run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps({
                "complete": False, "expected": 2, "persisted": 1,
                "missing": ["id"],
            }), ""
        )
        with self.assertRaises(ValueError):
            execute_backfill(self.source, self.conf)

    def test_daily_completion(self):
        dataset = self.root / "features.csv"
        dataset.write_text("issue_date\n2024-08-08\n")
        loaded = {
            "issue_date": "2024-08-08",
            "rows": [{"date": d} for d in self.days],
            "observations_processed": 3,
            "last_observation_date": "2024-08-08",
        }
        checked = {"accepted_rows": 3, "rejected_rows": 0}
        saved = {"rows_saved": 1, "path": str(dataset), "issue_date": "2024-08-08"}
        result = check_completion(
            self.source, loaded, checked, saved, {"enabled": False}, {}
        )
        self.assertTrue(result["complete"])
        self.assertEqual(result["watermark"], "2024-08-08")
        with self.assertRaises(ValueError):
            check_completion(
                self.source, {**loaded, "rows": loaded["rows"][:-1]},
                checked, saved, {"enabled": False}, {},
            )
        with self.assertRaises(ValueError):
            check_completion(
                self.source, loaded, checked, saved, {"enabled": False}, self.conf,
            )


if __name__ == "__main__":
    unittest.main()
