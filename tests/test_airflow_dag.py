from datetime import date
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from irrigation_edge_ai import weather_collect


ROOT = Path(__file__).resolve().parents[1]
DAG_ID = "irrigation_daily_dataops"
AIRFLOW_AVAILABLE = importlib.util.find_spec("airflow") is not None


@unittest.skipUnless(
    AIRFLOW_AVAILABLE,
    "Run this integration test in the pinned Airflow image.",
)
class AirflowDagIntegrationTests(unittest.TestCase):
    def test_import_offline_execution_and_idempotent_rerun(self):
        import pendulum

        issue_date = date(2025, 11, 11)
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            airflow_home = root / "airflow"
            airflow_home.mkdir()
            environment = {
                "AIRFLOW_HOME": str(airflow_home),
                "AIRFLOW_CONFIG": str(airflow_home / "airflow.cfg"),
                "AIRFLOW__CORE__DAGS_FOLDER": str(ROOT / "dags"),
                "AIRFLOW__CORE__LOAD_EXAMPLES": "False",
                "AIRFLOW__CORE__EXECUTOR": "SequentialExecutor",
                "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN": (
                    f"sqlite:///{airflow_home / 'metadata.db'}"
                ),
                "AIRFLOW_WEATHER_CACHE_DIR": str(root / "cache"),
                "AIRFLOW_DATAOPS_OUTPUT_DIR": str(root / "output"),
                "WEATHER_LATITUDE": "30.3342",
                "WEATHER_LONGITUDE": "-9.4972",
                "PYTHONPATH": os.pathsep.join(
                    [str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]
                ),
            }
            with patch.dict(os.environ, environment):
                from airflow.models import DagBag, DagRun
                from airflow.utils.db import initdb
                from airflow.utils.session import create_session
                from test_daily_dataops import api_response

                initdb()
                dag_bag = DagBag(
                    dag_folder=str(ROOT / "dags"),
                    include_examples=False,
                )
                self.assertEqual(dag_bag.import_errors, {})
                dag = dag_bag.get_dag(DAG_ID)
                self.assertIsNotNone(dag)

                with patch.object(
                    weather_collect,
                    "urlopen",
                    return_value=io.BytesIO(api_response(issue_date)),
                ):
                    first_run = dag.test(
                        execution_date=pendulum.datetime(
                            2025, 11, 12, 6, tz="Africa/Casablanca"
                        ),
                        run_conf={
                            "issue_date": issue_date.isoformat(),
                            "offline": False,
                        },
                    )

                self.assertEqual(first_run.state, "success")
                reports = list(
                    (
                        root
                        / "output"
                        / "reports"
                        / "irrigation_daily_dataops"
                    ).glob(f"{issue_date}__*.json")
                )
                self.assertEqual(len(reports), 1)
                report = json.loads(reports[0].read_text(encoding="utf-8"))
                self.assertEqual(report["status"], "SUCCESS")
                self.assertTrue(report["completion"]["complete"])
                self.assertEqual(report["completion"]["expected"], 8)
                self.assertEqual(report["completion"]["watermark"], issue_date.isoformat())
                self.assertEqual(report["backfill"], {"enabled": False})
                self.assertLess(report["duration_seconds"], 3600)
                dataset = (
                    root
                    / "output"
                    / "datasets"
                    / "weather_features_2025-11-11.csv"
                )
                first_content = dataset.read_bytes()
                self.assertEqual(stat.S_IMODE(dataset.stat().st_mode), 0o644)

                with patch.object(weather_collect, "urlopen") as open_url:
                    second_run = dag.test(
                        execution_date=pendulum.datetime(
                            2025, 11, 13, 6, tz="Africa/Casablanca"
                        ),
                        run_conf={
                            "issue_date": issue_date.isoformat(),
                            "offline": True,
                        },
                    )
                open_url.assert_not_called()

                self.assertEqual(second_run.state, "success")
                self.assertEqual(dataset.read_bytes(), first_content)
                self.assertEqual(
                    len(list((root / "output" / "datasets").glob("*.csv"))),
                    1,
                )

                failed_issue_date = date(2025, 10, 1)
                cli_result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "airflow",
                        "dags",
                        "test",
                        DAG_ID,
                        "2025-10-02T06:00:00+00:00",
                        "--conf",
                        json.dumps(
                            {
                                "issue_date": failed_issue_date.isoformat(),
                                "offline": True,
                            }
                        ),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=240,
                    env=os.environ.copy(),
                )
                self.assertNotEqual(
                    cli_result.returncode,
                    0,
                    cli_result.stdout + cli_result.stderr,
                )
                failure_reports = list(
                    (
                        root
                        / "output"
                        / "reports"
                        / "irrigation_daily_dataops"
                    ).glob(f"{failed_issue_date}__*.failure.json")
                )
                self.assertEqual(len(failure_reports), 1)
                main_reports = [
                    report_path
                    for report_path in (
                        root
                        / "output"
                        / "reports"
                        / "irrigation_daily_dataops"
                    ).glob(f"{failed_issue_date}__*.json")
                    if not report_path.name.endswith(".failure.json")
                ]
                self.assertEqual(len(main_reports), 1)
                failed_report = json.loads(
                    main_reports[0].read_text(encoding="utf-8")
                )
                with create_session() as session:
                    cli_runs = (
                        session.query(DagRun)
                        .filter_by(
                            dag_id=DAG_ID,
                            run_id=failed_report["run_id"],
                        )
                        .all()
                    )
                self.assertEqual(len(cli_runs), 1)
                self.assertEqual(cli_runs[0].state, "failed")
                self.assertEqual(failed_report["status"], "FAILED")
                self.assertEqual(failed_report["issue_date"], "2025-10-01")
                self.assertGreater(failed_report["duration_seconds"], 0)
                diagnostic = next(
                    error
                    for error in failed_report["errors"]
                    if "exception_type" in error
                )
                self.assertEqual(diagnostic["task_id"], "verify_weather_source")
                self.assertEqual(
                    diagnostic["exception_type"],
                    "WeatherCollectionError",
                )
                self.assertIn("Cache absent", diagnostic["error"])


if __name__ == "__main__":
    unittest.main()
