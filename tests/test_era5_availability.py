from datetime import date
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from irrigation_edge_ai.daily_dataops import DataOpsError, era5_historical_plan


class Era5AvailabilityTests(unittest.TestCase):
    def test_rejects_previous_day_for_scheduled_forecast(self):
        with self.assertRaisesRegex(DataOpsError, r"J=2026-12-22.*âge 1 j"):
            era5_historical_plan(date(2026, 12, 22), date(2026, 12, 23))

    def test_documents_historical_cutoff(self):
        result = era5_historical_plan(date(2026, 12, 16), date(2026, 12, 23))
        self.assertEqual(result["availability_mode"], "era5_historical")
        self.assertEqual(result["availability_reference_date"], "2026-12-23")
        self.assertEqual(result["last_observation_age_days"], 7)


@unittest.skipUnless(importlib.util.find_spec("airflow"), "Airflow is not installed")
class ScheduledEra5Tests(unittest.TestCase):
    def test_scheduled_context_rejects_recent_window_before_collection(self):
        import pendulum

        dag_path = Path(__file__).resolve().parents[1] / "dags/irrigation_daily_dataops.py"
        spec = importlib.util.spec_from_file_location("tmg50_test_dag", dag_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        context = {
            "dag_run": SimpleNamespace(conf={}),
            "data_interval_end": pendulum.datetime(
                2026, 12, 23, 6, tz="Africa/Casablanca"
            ),
        }
        self.assertEqual(module._issue_date(context), date(2026, 12, 22))
        with (
            patch.object(module, "collect_weather_for_issue") as collect,
            self.assertRaisesRegex(DataOpsError, r"J=2026-12-22.*âge 1 j"),
        ):
            module.verify_weather_source(**context)
        collect.assert_not_called()
