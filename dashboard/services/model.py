"""Inference adapters for weather-only dashboard observations."""

from __future__ import annotations

from datetime import date, timedelta
import math
import pickle
from pathlib import Path
from typing import Any

import pandas as pd

from irrigation_edge_ai.modeling import ModelingError, predict_from_weather_rows
from irrigation_edge_ai.temporal_preprocessing import (
    FEATURE_SCHEMA_VERSION,
    TARGET_COLUMN,
)
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS, build_weather_features


DEFAULT_MODEL_PATH = Path("models/irrigation_proxy/selected_model.joblib")
WEATHER_COLUMNS = (
    "temperature_mean_c",
    "precipitation_sum_mm",
    "relative_humidity_mean_pct",
    "et0_fao_mm",
)


def build_prediction_features(
    observations: pd.DataFrame,
    *,
    parcel: str,
    issue_date: date,
) -> dict[str, Any]:
    """Build the exact finite 24-feature input from eight unique weather days."""
    subset = observations.loc[observations["parcel"] == parcel].copy()
    if "record_type" in subset:
        subset = subset.loc[subset["record_type"] == "weather"]
    if subset.empty:
        raise ModelingError(f"Aucune observation météo disponible pour {parcel}.")

    timestamps = pd.to_datetime(subset["date"], utc=True, errors="coerce")
    if timestamps.isna().any():
        raise ModelingError("Les observations météo contiennent une date invalide.")
    subset["issue_day"] = timestamps.dt.date
    if subset["issue_day"].duplicated().any():
        raise ModelingError(
            "Les observations météo de la parcelle contiennent des dates dupliquées."
        )

    first_day = issue_date - timedelta(days=7)
    expected_days = {
        first_day + timedelta(days=offset)
        for offset in range(8)
    }
    window = subset.loc[subset["issue_day"].isin(expected_days)].sort_values("issue_day")
    actual_days = set(window["issue_day"])
    if actual_days != expected_days:
        missing_days = sorted(expected_days - actual_days)
        raise ModelingError(
            "La prédiction exige huit jours météo quotidiens consécutifs "
            f"(du {first_day} au {issue_date}); dates absentes : "
            + ", ".join(day.isoformat() for day in missing_days)
            + "."
        )

    weather_rows: list[dict[str, Any]] = []
    for row in window.to_dict(orient="records"):
        weather_row: dict[str, Any] = {"date": row["issue_day"].isoformat()}
        for column in WEATHER_COLUMNS:
            value = pd.to_numeric(row[column], errors="coerce")
            if pd.isna(value) or not math.isfinite(float(value)):
                raise ModelingError(
                    f"La variable météo {column} est absente ou invalide "
                    f"pour le {row['issue_day']}."
                )
            weather_row[column] = float(value)
        weather_rows.append(weather_row)

    source = str(window.iloc[-1].get("source") or "dashboard-weather")
    feature_row = next(
        iter(
            build_weather_features(
                weather_rows,
                [issue_date],
                weather_source=source,
                availability_delay_days=0,
            )
        )
    )
    feature_values = {name: feature_row[name] for name in FEATURE_COLUMNS}
    for name, value in feature_values.items():
        if value is None:
            raise ModelingError(
                f"La variable {name} est absente; cette fenêtre météo "
                "est incompatible avec le modèle."
            )
        if name != "season" and not math.isfinite(float(value)):
            raise ModelingError(
                f"La variable {name} n'est pas finie; prédiction refusée."
            )
    return feature_values


def predict_observation(
    observations: pd.DataFrame,
    *,
    parcel: str,
    issue_date: date,
    model_path: Path = DEFAULT_MODEL_PATH,
) -> dict[str, object]:
    """Run the local model on a complete, unique eight-day weather window."""
    weather_rows = _rows_for_local_model(
        observations,
        parcel=parcel,
        issue_date=issue_date,
    )
    try:
        return predict_from_weather_rows(
            weather_rows,
            model_path,
            issue_date,
            weather_source="dashboard-selected-weather",
        )
    except ModelingError:
        raise
    except (
        OSError,
        EOFError,
        ValueError,
        ImportError,
        pickle.UnpicklingError,
        KeyError,
        TypeError,
    ) as error:
        raise ModelingError(f"Chargement ou inférence locale impossible : {error}") from error


def load_local_model_metadata(
    model_path: Path = DEFAULT_MODEL_PATH,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read provenance from the exact local artifact used for inference."""
    try:
        import joblib
    except ImportError as error:
        return None, str(error)
    try:
        artifact = joblib.load(model_path)
    except (
        OSError,
        EOFError,
        ValueError,
        ImportError,
        pickle.UnpicklingError,
        AttributeError,
        TypeError,
    ) as error:
        return None, str(error)
    if (
        not isinstance(artifact, dict)
        or artifact.get("schema_version") != FEATURE_SCHEMA_VERSION
        or tuple(artifact.get("feature_names", ())) != FEATURE_COLUMNS
        or artifact.get("target") != TARGET_COLUMN
        or not callable(getattr(artifact.get("model"), "predict", None))
    ):
        return None, "L'artefact local ne respecte pas le schéma du modèle."

    source_hash = artifact.get("source_sha256")
    seed = artifact.get("seed")
    version = None
    if (
        isinstance(source_hash, str)
        and len(source_hash) >= 12
        and isinstance(seed, int)
        and not isinstance(seed, bool)
    ):
        version = f"local-{source_hash[:12]}-{seed}"
    return (
        {
            "algorithm": artifact.get("model_name"),
            "model_version": version,
            "source": "local_training",
            "source_sha256": source_hash,
            "target": artifact["target"],
            "target_status": artifact.get("target_status"),
            "unit": "mm/jour",
            "horizon_days": 1,
        },
        None,
    )


def _rows_for_local_model(
    observations: pd.DataFrame,
    *,
    parcel: str,
    issue_date: date,
) -> list[dict[str, Any]]:
    build_prediction_features(
        observations,
        parcel=parcel,
        issue_date=issue_date,
    )
    subset = observations.loc[observations["parcel"] == parcel].copy()
    if "record_type" in subset:
        subset = subset.loc[subset["record_type"] == "weather"]
    timestamps = pd.to_datetime(subset["date"], utc=True, errors="coerce")
    subset["issue_day"] = timestamps.dt.date
    first_day = issue_date - timedelta(days=7)
    window = subset.loc[
        subset["issue_day"].between(first_day, issue_date)
    ].sort_values("issue_day")
    rows: list[dict[str, Any]] = []
    for record in window.to_dict(orient="records"):
        row: dict[str, Any] = {"date": record["issue_day"].isoformat()}
        for column in WEATHER_COLUMNS:
            row[column] = float(record[column])
        rows.append(row)
    return rows
