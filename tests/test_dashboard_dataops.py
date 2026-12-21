import json
import tempfile
import unittest
from pathlib import Path

from dashboard.services.dataops import load_pipeline_history


class DashboardDataOpsTests(unittest.TestCase):
    def test_loads_latest_run_metrics_errors_and_history(self):
        with tempfile.TemporaryDirectory() as directory:
            report_dir = Path(directory)
            (report_dir / "2025-11-11__manual.json").write_text(
                json.dumps(
                    {
                        "run_id": "manual__2025-11-11",
                        "issue_date": "2025-11-11",
                        "status": "SUCCESS",
                        "duration_seconds": 9.5,
                        "observations_processed": 8,
                        "provenance": {
                            "pipeline_started_at_utc": "2025-11-11T06:00:00+00:00"
                        },
                        "errors": [],
                    }
                ),
                encoding="utf-8",
            )
            (report_dir / "2025-11-12__manual.json").write_text(
                json.dumps(
                    {
                        "run_id": "manual__2025-11-12",
                        "issue_date": "2025-11-12",
                        "status": "FAILED",
                        "duration_seconds": 13.25,
                        "observations_processed": None,
                        "provenance": {
                            "pipeline_started_at_utc": "2025-11-12T06:00:00+00:00"
                        },
                        "errors": [
                            {"task_id": "check_weather_quality", "state": "failed"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (report_dir / "2025-11-12__manual.failure.json").write_text(
                json.dumps(
                    {
                        "task_id": "check_weather_quality",
                        "error": "humidity is incomplete",
                        "recorded_at_utc": "2025-11-12T06:00:13+00:00",
                    }
                ),
                encoding="utf-8",
            )

            history = load_pipeline_history(report_dir)

        self.assertEqual(len(history.runs), 2)
        self.assertEqual(history.latest.status, "FAILED")
        self.assertEqual(history.latest.run_id, "manual__2025-11-12")
        self.assertEqual(history.latest.duration_seconds, 13.25)
        self.assertIsNone(history.latest.observations_processed)
        self.assertTrue(any("humidity is incomplete" in error for error in history.latest.errors))
        self.assertEqual(history.runs[1].observations_processed, 8)
        self.assertEqual(history.errors, ())

    def test_missing_and_invalid_reports_are_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            report_dir = Path(directory) / "missing"
            missing = load_pipeline_history(report_dir)
            report_dir.mkdir()
            (report_dir / "invalid.json").write_text("{", encoding="utf-8")
            invalid = load_pipeline_history(report_dir)

        self.assertIsNone(missing.latest)
        self.assertIn("absent", missing.errors[0])
        self.assertIsNone(invalid.latest)
        self.assertIn("invalid.json", invalid.errors[0])


if __name__ == "__main__":
    unittest.main()
