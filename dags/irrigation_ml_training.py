"""TMGROUP-43: validated dataset to reproducible ML training DAG."""

from datetime import timedelta
import os
from pathlib import Path

import pendulum
from airflow import DAG
from airflow.exceptions import AirflowException
from airflow.operators.python import PythonOperator

from irrigation_edge_ai.tmg43_orchestration import (
    DEFAULT_MAX_MAE_MM_DAY,
    DEFAULT_MAX_RMSE_MM_DAY,
    TrainingGateError,
    run_training,
    write_report,
)


DAG_ID = "irrigation_ml_training"


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise TrainingGateError(f"{name} doit être numérique.") from exc


def train_model(**context):
    dag_run = context["dag_run"]
    conf = dag_run.conf or {}
    dataset = Path(conf.get("dataset", "/opt/airflow/datasets/tmg14/weather_2021_2025.csv"))
    output_dir = Path(conf.get("output_dir", "/opt/airflow/models/tmg43"))
    preprocessing_dir = Path(conf.get("preprocessing_dir", "/opt/airflow/data/tmg43/preprocessing"))
    seed = int(conf.get("seed", 42))
    tracking_uri = os.getenv("MLFLOW_TRACKING_URI")
    report = run_training(
        dataset,
        output_dir,
        preprocessing_dir,
        seed=seed,
        tracking_uri=tracking_uri,
        max_mae_mm_day=_float_env(
            "TMGROUP43_MAX_MAE_MM_DAY", DEFAULT_MAX_MAE_MM_DAY
        ),
        max_rmse_mm_day=_float_env(
            "TMGROUP43_MAX_RMSE_MM_DAY", DEFAULT_MAX_RMSE_MM_DAY
        ),
    )
    report_path = write_report(
        Path(conf.get("report", "/opt/airflow/data/tmg43/report.json")),
        report,
    )
    context["ti"].xcom_push(key="training_report", value=str(report_path))
    if report["quality_gate"]["passed"] is False:
        raise AirflowException(
            f"Promotion bloquée par les seuils de qualité: {report_path}"
        )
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
