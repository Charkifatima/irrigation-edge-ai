"""Daily, resource-bounded weather preparation for irrigation forecasts."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
from typing import Any

import pendulum
from airflow import DAG
from airflow.exceptions import AirflowException
from airflow.operators.python import PythonOperator
from airflow.sensors.python import PythonSensor
from airflow.utils.trigger_rule import TriggerRule

from irrigation_edge_ai.daily_dataops import (
    DEFAULT_STUDY_AREA_LATITUDE,
    DEFAULT_STUDY_AREA_LONGITUDE,
    DataOpsError,
    build_daily_features,
    calculate_duration_seconds,
    clean_weather_rows,
    collect_weather_for_issue,
    era5_historical_plan,
    load_weather_source,
    save_daily_features,
    validate_weather_rows,
    write_execution_report,
)


from irrigation_edge_ai.airflow_tmg41 import (
    backfill_period,
    batch_available,
    check_completion,
    execute_backfill,
)
from irrigation_edge_ai.pipeline_alerts import airflow_failure_callback


DAG_ID = "irrigation_daily_dataops"
LOCAL_TIMEZONE = pendulum.timezone("Africa/Casablanca")
REPORT_TASK_ID = "write_execution_report"
logger = logging.getLogger(__name__)


class PipelineExecutionFailed(AirflowException):
    """Raised after persisting the report for a failed pipeline run."""


def _issue_date(context: dict[str, Any]) -> date:
    dag_run = context.get("dag_run")
    if dag_run is None:
        raise DataOpsError("Le contexte Airflow ne contient pas de dag_run.")

    conf = dag_run.conf or {}
    configured_date = conf.get("issue_date")
    if configured_date is not None:
        if not isinstance(configured_date, str):
            raise DataOpsError("issue_date doit être une chaîne AAAA-MM-JJ.")
        try:
            parsed_date = date.fromisoformat(configured_date)
        except ValueError as exc:
            raise DataOpsError("issue_date n'est pas une date AAAA-MM-JJ valide.") from exc
        if parsed_date.isoformat() != configured_date:
            raise DataOpsError("issue_date doit respecter le format AAAA-MM-JJ.")
        return parsed_date

    interval_end = context.get("data_interval_end")
    if interval_end is None:
        raise DataOpsError("Le contexte Airflow ne contient pas data_interval_end.")
    return interval_end.in_timezone(LOCAL_TIMEZONE).date() - timedelta(days=1)


def _offline_mode(context: dict[str, Any]) -> bool:
    dag_run = context.get("dag_run")
    conf = dag_run.conf or {} if dag_run is not None else {}
    offline = conf.get("offline", False)
    if type(offline) is not bool:
        raise DataOpsError("Le paramètre offline doit être un booléen.")
    return offline


def _coordinate(name: str, default: float) -> float:
    value = os.getenv(name, str(default))
    try:
        return float(value)
    except ValueError as exc:
        raise DataOpsError(f"{name} doit être numérique.") from exc


def _cache_directory() -> Path:
    return Path(os.getenv("AIRFLOW_WEATHER_CACHE_DIR", "/opt/airflow/cache"))


def _output_directory() -> Path:
    return Path(os.getenv("AIRFLOW_DATAOPS_OUTPUT_DIR", "/opt/airflow/data"))


def verify_weather_source(**context: Any) -> dict[str, Any]:
    issue_date = _issue_date(context)
    execution_started_at = datetime.now(timezone.utc)
    conf = context["dag_run"].conf or {}
    if conf.get("issue_date") is None:
        # Keep the original scheduled cutoff even if the task runs or retries later.
        reference_date = context["data_interval_end"].in_timezone(LOCAL_TIMEZONE).date()
    else:
        reference_date = execution_started_at.astimezone(LOCAL_TIMEZONE).date()
    plan = era5_historical_plan(issue_date, reference_date)
    source = collect_weather_for_issue(
        issue_date,
        _cache_directory(),
        latitude=_coordinate("WEATHER_LATITUDE", DEFAULT_STUDY_AREA_LATITUDE),
        longitude=_coordinate("WEATHER_LONGITUDE", DEFAULT_STUDY_AREA_LONGITUDE),
        offline=_offline_mode(context),
    )
    source.update(plan)
    source["pipeline_started_at_utc"] = execution_started_at.isoformat()
    return source


def wait_for_weather_data(**context: Any) -> bool:
    source = context["ti"].xcom_pull(task_ids="verify_weather_source")
    if not isinstance(source, dict):
        raise DataOpsError("La source meteo est absente.")
    backfill_period(context["dag_run"].conf or {}, source)
    available = batch_available(source)
    logger.info("Disponibilite du lot meteo : %s", available)
    return available


def load_weather_data(**context: Any) -> dict[str, Any]:
    source = context["ti"].xcom_pull(task_ids="verify_weather_source")
    if not isinstance(source, dict):
        raise DataOpsError("La tâche de vérification n'a fourni aucune source.")
    issue_date = _issue_date(context)
    rows, metadata = load_weather_source(source, issue_date)
    return {
        "issue_date": issue_date.isoformat(),
        "rows": rows,
        "metadata": metadata,
        "observations_processed": len(rows),
        "last_observation_date": metadata["returned_period"]["end_date"],
    }


def check_weather_quality(**context: Any) -> dict[str, Any]:
    loaded = context["ti"].xcom_pull(task_ids="load_weather_data")
    if not isinstance(loaded, dict):
        raise DataOpsError("La tâche de chargement n'a fourni aucune donnée.")
    issue_date = date.fromisoformat(loaded["issue_date"])
    valid_rows = validate_weather_rows(
        loaded["rows"],
        loaded["metadata"],
        issue_date,
    )
    return {
        "issue_date": issue_date.isoformat(),
        "rows": valid_rows,
        "accepted_rows": len(valid_rows),
        "rejected_rows": 0,
    }


def build_weather_features(**context: Any) -> dict[str, Any]:
    cleaned = context["ti"].xcom_pull(task_ids="clean_weather_data")
    loaded = context["ti"].xcom_pull(task_ids="load_weather_data")
    if not isinstance(cleaned, dict) or not isinstance(loaded, dict):
        raise DataOpsError("Le nettoyage n'a fourni aucune donnée.")
    issue_date = date.fromisoformat(cleaned["issue_date"])
    feature = build_daily_features(
        cleaned["rows"],
        issue_date,
        loaded["metadata"],
    )
    return {
        key: value.isoformat() if isinstance(value, date) else value
        for key, value in feature.items()
    }


def clean_weather_data(**context: Any) -> dict[str, Any]:
    checked = context["ti"].xcom_pull(task_ids="check_weather_quality")
    if not isinstance(checked, dict):
        raise DataOpsError("Les contrôles qualité n'ont fourni aucune donnée.")
    rows = clean_weather_rows(checked["rows"])
    return {
        "issue_date": checked["issue_date"],
        "rows": rows,
        "rows_cleaned": len(rows),
    }


def save_prepared_dataset(**context: Any) -> dict[str, Any]:
    feature = context["ti"].xcom_pull(task_ids="build_weather_features")
    if not isinstance(feature, dict):
        raise DataOpsError("La tâche de features n'a fourni aucune ligne.")
    output_path = save_daily_features(feature, _output_directory())
    return {
        "path": str(output_path),
        "rows_saved": 1,
        "issue_date": feature["issue_date"],
    }


def backfill_weather(**context: Any) -> dict[str, Any]:
    source = context["ti"].xcom_pull(task_ids="verify_weather_source")
    return execute_backfill(source, context["dag_run"].conf or {})


def check_expected_batch(**context: Any) -> dict[str, Any]:
    ti = context["ti"]
    return check_completion(
        ti.xcom_pull(task_ids="verify_weather_source"),
        ti.xcom_pull(task_ids="load_weather_data"),
        ti.xcom_pull(task_ids="check_weather_quality"),
        ti.xcom_pull(task_ids="save_prepared_dataset"),
        ti.xcom_pull(task_ids="backfill_weather"),
        context["dag_run"].conf or {},
    )


def record_task_failure(context: dict[str, Any]) -> None:
    exception = context.get("exception")
    if exception is None:
        raise DataOpsError("Airflow n'a fourni aucun détail de l'échec.")

    issue_date = _issue_date(context)
    dag_run = context["dag_run"]
    task_instance = context["ti"]
    if (
        task_instance.task_id == REPORT_TASK_ID
        and isinstance(exception, PipelineExecutionFailed)
    ):
        logger.error("Le DAG est marqué en échec après écriture du rapport: %s", exception)
        return

    run_id = dag_run.run_id
    details = {
        "task_id": task_instance.task_id,
        "exception_type": type(exception).__name__,
        "error": str(exception),
        "rejected_rows": getattr(exception, "rejected_rows", None),
        "log_url": task_instance.log_url,
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    failure_path = write_execution_report(
        details,
        _output_directory(),
        issue_date,
        run_id + ".failure",
    )
    logger.error("Échec du traitement; détails enregistrés dans %s", failure_path)


def record_failure_and_alert(context: dict[str, Any]) -> None:
    try:
        record_task_failure(context)
    finally:
        task = context["ti"]
        duplicate = (
            task.task_id == REPORT_TASK_ID
            and isinstance(context.get("exception"), PipelineExecutionFailed)
        )
        if os.getenv("TMGROUP41_SMTP_ENABLED", "0") == "1" and not duplicate:
            try:
                airflow_failure_callback(context)
            except Exception:
                logger.exception("Alerte SMTP non envoyee; echec initial conserve.")


def write_run_report(**context: Any) -> dict[str, Any]:
    dag_run = context["dag_run"]
    task_instance = context["ti"]
    issue_date = _issue_date(context)
    run_id = dag_run.run_id
    task_states = dag_run.get_task_instances()
    failed_tasks = [
        item
        for item in task_states
        if item.task_id != REPORT_TASK_ID
        and item.state in {"failed", "upstream_failed"}
    ]
    status = "FAILED" if failed_tasks else "SUCCESS"

    source = task_instance.xcom_pull(task_ids="verify_weather_source")
    loaded = task_instance.xcom_pull(task_ids="load_weather_data")
    quality = task_instance.xcom_pull(task_ids="check_weather_quality")
    cleaned = task_instance.xcom_pull(task_ids="clean_weather_data")
    saved = task_instance.xcom_pull(task_ids="save_prepared_dataset")

    safe_run_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", run_id)
    failure_path = (
        _output_directory()
        / "reports"
        / "irrigation_daily_dataops"
        / f"{issue_date}__{safe_run_id}.failure.json"
    )
    failure_details = None
    if failure_path.exists():
        try:
            failure_details = json.loads(failure_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DataOpsError(
                f"Impossible de lire le rapport d'échec {failure_path}: {exc}"
            ) from exc

    finished_at = datetime.now(timezone.utc)
    execution_started_at = (
        source.get("pipeline_started_at_utc")
        if isinstance(source, dict)
        else None
    )
    if execution_started_at is None:
        task_start_dates = [
            item.start_date
            for item in task_states
            if item.task_id != REPORT_TASK_ID and item.start_date is not None
        ]
        if task_start_dates:
            execution_started_at = min(task_start_dates)
    duration_seconds = calculate_duration_seconds(
        execution_started_at,
        finished_at,
    )

    errors = [
        {
            "task_id": item.task_id,
            "state": item.state,
            "log_url": item.log_url,
        }
        for item in failed_tasks
    ]
    if failure_details is not None:
        errors.append(failure_details)

    report = {
        "dag_id": DAG_ID,
        "run_id": run_id,
        "issue_date": issue_date.isoformat(),
        "target_date": (issue_date + timedelta(days=1)).isoformat(),
        "status": status,
        "observations_processed": (
            loaded.get("observations_processed") if isinstance(loaded, dict) else None
        ),
        "rows_rejected": (
            quality.get("rejected_rows")
            if isinstance(quality, dict)
            else (
                failure_details.get("rejected_rows")
                if isinstance(failure_details, dict)
                else None
            )
        ),
        "rows_cleaned": (
            cleaned.get("rows_cleaned") if isinstance(cleaned, dict) else 0
        ),
        "rows_saved": saved.get("rows_saved") if isinstance(saved, dict) else 0,
        "last_observation_date": (
            loaded.get("last_observation_date") if isinstance(loaded, dict) else None
        ),
        "duration_seconds": duration_seconds,
        "provenance": source,
        "errors": errors,
        "artifacts": saved,
        "completion": task_instance.xcom_pull(task_ids="check_expected_batch"),
        "backfill": task_instance.xcom_pull(task_ids="backfill_weather"),
    }
    report_path = write_execution_report(
        report,
        _output_directory(),
        issue_date,
        run_id,
    )
    logger.info("Bilan du DAG : %s", json.dumps(report, ensure_ascii=False))
    logger.info("Rapport écrit dans %s", report_path)
    if status == "FAILED":
        raise PipelineExecutionFailed(
            f"Le pipeline {DAG_ID} a échoué; diagnostic conservé dans {report_path}."
        )
    return report


with DAG(
    dag_id=DAG_ID,
    description="Collecte, contrôle et préparation quotidienne des features météo J+1.",
    schedule="0 6 * * *",
    start_date=pendulum.datetime(2025, 1, 1, tz="Africa/Casablanca"),
    catchup=False,
    max_active_runs=1,
    max_active_tasks=1,
    default_args={
        "owner": "irrigation-edge-ai",
        "retries": 1,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=10),
        "on_failure_callback": record_failure_and_alert,
    },
    tags=["dataops", "weather", "tmg-40"],
) as dag:
    source = PythonOperator(
        task_id="verify_weather_source",
        python_callable=verify_weather_source,
    )
    availability = PythonSensor(
        task_id="wait_for_weather_data",
        python_callable=wait_for_weather_data,
        mode="reschedule",
        poke_interval=5,
        timeout=60,
        retries=0,
    )
    load = PythonOperator(
        task_id="load_weather_data",
        python_callable=load_weather_data,
    )
    quality = PythonOperator(
        task_id="check_weather_quality",
        python_callable=check_weather_quality,
    )
    clean = PythonOperator(
        task_id="clean_weather_data",
        python_callable=clean_weather_data,
    )
    features = PythonOperator(
        task_id="build_weather_features",
        python_callable=build_weather_features,
    )
    save = PythonOperator(
        task_id="save_prepared_dataset",
        python_callable=save_prepared_dataset,
    )
    backfill = PythonOperator(
        task_id="backfill_weather",
        python_callable=backfill_weather,
    )
    completion = PythonOperator(
        task_id="check_expected_batch",
        python_callable=check_expected_batch,
    )
    report = PythonOperator(
        task_id=REPORT_TASK_ID,
        python_callable=write_run_report,
        trigger_rule=TriggerRule.ALL_DONE,
        retries=0,
    )

    source >> availability >> load >> quality >> clean >> features >> save
    save >> backfill >> completion >> report
