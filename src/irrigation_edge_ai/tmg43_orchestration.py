"""TMGROUP-43 orchestration helpers for Airflow training runs."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from . import modeling


DEFAULT_MAX_MAE_MM_DAY = 5.0
DEFAULT_MAX_RMSE_MM_DAY = 6.0
REQUIRED_COLUMNS = (
    "date",
    "temperature_mean_c",
    "temperature_max_c",
    "temperature_min_c",
    "precipitation_sum_mm",
)


class TrainingGateError(RuntimeError):
    """Raised when dataset or model quality validation fails."""


def validate_dataset(path: Path, *, min_rows: int = 100) -> dict[str, Any]:
    if not path.is_file():
        raise TrainingGateError(f"Dataset introuvable: {path}")

    frame = pd.read_csv(path)
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise TrainingGateError(
            "Colonnes dataset obligatoires absentes: " + ", ".join(missing)
        )
    if len(frame) < min_rows:
        raise TrainingGateError(
            f"Dataset insuffisant: {len(frame)} lignes, minimum {min_rows}."
        )
    if frame[list(REQUIRED_COLUMNS)].isna().any().any():
        raise TrainingGateError("Le dataset contient des valeurs obligatoires nulles.")

    try:
        dates = pd.to_datetime(frame["date"], errors="raise")
    except (TypeError, ValueError) as exc:
        raise TrainingGateError("La colonne date contient des valeurs invalides.") from exc

    return {
        "path": str(path),
        "sha256": sha256(path.read_bytes()).hexdigest(),
        "rows": len(frame),
        "date_start": dates.min().date().isoformat(),
        "date_end": dates.max().date().isoformat(),
    }


def quality_gate(
    run_metrics: Mapping[str, Any],
    *,
    max_mae_mm_day: float = DEFAULT_MAX_MAE_MM_DAY,
    max_rmse_mm_day: float = DEFAULT_MAX_RMSE_MM_DAY,
) -> dict[str, Any]:
    selected_model = run_metrics.get("selected_model")
    validation_metrics = run_metrics.get("validation_metrics")
    if not isinstance(validation_metrics, Mapping) or selected_model not in validation_metrics:
        raise TrainingGateError("Métriques de validation du modèle sélectionné absentes.")

    metrics = validation_metrics[selected_model]
    try:
        mae = float(metrics["mae_mm_day"])
        rmse = float(metrics["rmse_mm_day"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TrainingGateError("MAE/RMSE du modèle sélectionné invalides.") from exc

    checks = {
        "mae_mm_day": {"value": mae, "maximum": max_mae_mm_day, "passed": mae <= max_mae_mm_day},
        "rmse_mm_day": {
            "value": rmse,
            "maximum": max_rmse_mm_day,
            "passed": rmse <= max_rmse_mm_day,
        },
    }
    passed = all(check["passed"] for check in checks.values())
    return {
        "passed": passed,
        "selected_model": selected_model,
        "checks": checks,
    }


def _selected_training_run_id(run_metrics: Mapping[str, Any]) -> str | None:
    mlflow = run_metrics.get("mlflow")
    if not isinstance(mlflow, Mapping):
        return None
    runs = mlflow.get("runs")
    if not isinstance(runs, Mapping):
        return None
    selected = run_metrics.get("selected_model")
    selected_run = runs.get(selected)
    if not isinstance(selected_run, Mapping):
        return None
    run_id = selected_run.get("run_id")
    return str(run_id) if run_id else None


def run_training(
    dataset: Path,
    output_dir: Path,
    preprocessing_dir: Path,
    *,
    seed: int = 42,
    tracking_uri: str | None = None,
    max_mae_mm_day: float = DEFAULT_MAX_MAE_MM_DAY,
    max_rmse_mm_day: float = DEFAULT_MAX_RMSE_MM_DAY,
) -> dict[str, Any]:
    dataset_result = validate_dataset(dataset)
    metrics = modeling.train(
        dataset,
        output_dir,
        seed=seed,
        tracking_uri=tracking_uri,
        preprocessing_dir=preprocessing_dir,
    )
    gate = quality_gate(
        metrics,
        max_mae_mm_day=max_mae_mm_day,
        max_rmse_mm_day=max_rmse_mm_day,
    )
    report: dict[str, Any] = {
        "dataset": dataset_result,
        "quality_gate": gate,
        "promotion": "not_attempted",
    }
    if not gate["passed"]:
        report["promotion"] = "blocked_quality_gate"
        report["reason"] = "Les seuils de qualité ne sont pas atteints."
        return report

    run_id = _selected_training_run_id(metrics)
    if run_id is None:
        report["registry"] = "not_attempted_mlflow_run_unavailable"
        report["promotion"] = "candidate_not_set"
        return report

    from .model_registry import register_trained_run, set_candidate

    registered = register_trained_run(run_id, tracking_uri=tracking_uri)
    version = registered["version"]
    candidate = set_candidate(
        version,
        actor=os.getenv("TMGROUP43_REGISTRY_ACTOR", "airflow-tmg43"),
        approval_status="pending",
        tracking_uri=tracking_uri,
    )
    report["registry"] = registered
    report["candidate"] = candidate
    report["promotion"] = "blocked_explicit_promotion_required"
    return report


def write_report(path: Path, report: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path
