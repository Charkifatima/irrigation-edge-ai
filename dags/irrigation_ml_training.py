"""TMGROUP-43: validated dataset to reproducible ML training DAG."""

from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess

import pendulum
from airflow import DAG
from airflow.exceptions import AirflowException
from airflow.operators.python import PythonOperator

DAG_ID = "irrigation_ml_training"


def train_model(**context):
    dag_run = context["dag_run"]
    conf = dag_run.conf or {}
    dataset = Path(conf.get("dataset", "/opt/airflow/datasets/tmg14/weather_2021_2025.csv"))
    output_dir = Path(conf.get("output_dir", "/opt/airflow/models/tmg43"))
    preprocessing_dir = Path(conf.get("preprocessing_dir", "/opt/airflow/data/tmg43/preprocessing"))
    seed = int(conf.get("seed", 42))
    report_path = Path(conf.get("report", "/opt/airflow/data/tmg43/report.json"))
    python = os.getenv("TMGROUP43_PYTHON", "/opt/airflow/tmg43-venv/bin/python")
    subprocess.run(
        [
            python, "-m", "irrigation_edge_ai.tmg43_orchestration",
            "--dataset", str(dataset),
            "--output-dir", str(output_dir),
            "--preprocessing-dir", str(preprocessing_dir),
            "--seed", str(seed),
            "--report", str(report_path),
        ],
        check=True,
        timeout=25 * 60,
        env={**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
             "MKL_NUM_THREADS": "1"},
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    context["ti"].xcom_push(key="training_report", value=str(report_path))
    if report["quality_gate"]["passed"] is False:
        raise AirflowException(
            f"Promotion bloquée par les seuils de qualité: {report_path}"
        )
    if report.get("promotion") == "candidate_not_set":
        raise AirflowException(f"Run MLflow indisponible; candidate non créé: {report_path}")
    return report


with DAG(
    dag_id=DAG_ID,
    description="TMGROUP-43: dataset validation, training, MLflow and quality gate.",
    schedule=None,
    start_date=pendulum.datetime(2025, 1, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "irrigation-edge-ai",
        "retries": 1,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=30),
    },
    tags=["ml", "training", "mlflow", "tmg-43"],
) as dag:
    train = PythonOperator(
        task_id="validate_train_and_gate",
        python_callable=train_model,
    )
