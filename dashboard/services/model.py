"""Inference adapter for the existing trained irrigation-proxy model."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from irrigation_edge_ai.modeling import predict_from_weather_rows


DEFAULT_MODEL_PATH = Path("models/irrigation_proxy/selected_model.joblib")


def predict_observation(
    observations: pd.DataFrame,
    *,
    parcel: str,
    issue_date: date,
    model_path: Path = DEFAULT_MODEL_PATH,
) -> dict[str, object]:
    """Run the repository's trained model on one selected parcel's weather."""
    subset = observations.loc[observations["parcel"] == parcel].sort_values("date")
    rows: list[dict[str, Any]] = []
    for record in subset.to_dict(orient="records"):
        timestamp = pd.Timestamp(record["date"])
        row: dict[str, Any] = {"date": timestamp.date().isoformat()}
        for column in (
            "temperature_mean_c",
            "precipitation_sum_mm",
            "relative_humidity_mean_pct",
            "et0_fao_mm",
        ):
            value = record[column]
            row[column] = None if pd.isna(value) else float(value)
        rows.append(row)

    return predict_from_weather_rows(
        rows,
        model_path,
        issue_date,
        weather_source="dashboard-selected-observations",
    )
