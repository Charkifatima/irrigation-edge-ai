"""Load historical and PostgreSQL observations for the dashboard."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Mapping

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from irrigation_edge_ai.config import get_database_url


DEFAULT_DATASET_PATH = Path("datasets/tmg14/weather_2021_2025.csv")
WEATHER_COLUMNS = (
    "temperature_mean_c",
    "precipitation_sum_mm",
    "relative_humidity_mean_pct",
    "et0_fao_mm",
)
OBSERVATION_COLUMNS = (
    "date",
    "parcel",
    *WEATHER_COLUMNS,
    "soil_moisture_pct",
    "source",
    "record_type",
    "simulated",
    "sensor_id",
    "air_temperature_c",
    "relative_humidity_pct",
)
DATABASE_VARIABLES = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")

WEATHER_QUERY = text(
    """
    SELECT observation_date, measurements, latitude, longitude, source,
           model, collection_mode, missing_variables
    FROM weather_measurements
    ORDER BY observation_date
    """
)
SENSOR_QUERY = text(
    """
    SELECT p.name AS parcel, s.id AS sensor_id, m.timestamp_utc, m.soil_moisture_pct,
           m.air_temperature_c, m.relative_humidity_pct, m.simulated
    FROM measurements AS m
    JOIN sensors AS s ON s.id = m.sensor_id
    JOIN parcels AS p ON p.id = s.parcel_id
    ORDER BY m.timestamp_utc
    """
)


@dataclass(frozen=True)
class DashboardData:
    weather_observations: pd.DataFrame
    sensor_measurements: pd.DataFrame
    source: str
    postgres_status: str
    postgres_error: str | None = None
    sensor_status: str = "Non disponible"


def _empty_observations() -> pd.DataFrame:
    return pd.DataFrame(columns=OBSERVATION_COLUMNS)


def _frame(records: list[dict[str, Any]]) -> pd.DataFrame:
    if not records:
        return _empty_observations()
    frame = pd.DataFrame.from_records(records)
    for column in OBSERVATION_COLUMNS:
        if column not in frame:
            frame[column] = None
    frame = frame.loc[:, OBSERVATION_COLUMNS]
    frame["date"] = pd.to_datetime(frame["date"], utc=True, errors="coerce")
    if frame["date"].isna().any():
        raise ValueError("La source contient une date invalide.")
    for column in (
        *WEATHER_COLUMNS,
        "soil_moisture_pct",
        "air_temperature_c",
        "relative_humidity_pct",
    ):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame["record_type"].eq("weather").any():
        daily_dates = frame.loc[frame["record_type"].eq("weather"), ["parcel", "date"]]
        duplicate_dates = daily_dates.assign(
            date=daily_dates["date"].dt.date
        ).duplicated(["parcel", "date"])
        if duplicate_dates.any():
            raise ValueError("La source météo contient des dates quotidiennes dupliquées.")
    return frame.sort_values("date").reset_index(drop=True)


def load_historical_data(path: Path = DEFAULT_DATASET_PATH) -> pd.DataFrame:
    """Load the tracked TMGROUP-14 historical weather CSV."""
    frame = pd.read_csv(path)
    required = {"date", *WEATHER_COLUMNS}
    missing_columns = sorted(required.difference(frame.columns))
    if missing_columns:
        raise ValueError(
            "Colonnes absentes du dataset historique : "
            + ", ".join(missing_columns)
        )
    dates = pd.to_datetime(frame["date"], utc=True, errors="coerce")
    if dates.isna().any():
        raise ValueError("Le dataset historique contient des dates invalides.")
    if dates.dt.date.duplicated().any():
        raise ValueError("Le dataset historique contient des dates dupliquées.")

    records: list[dict[str, Any]] = []
    for index, row in frame.iterrows():
        records.append(
            {
                "date": dates.iloc[index],
                "parcel": "Aït Melloul · ERA5 (30.25, -9.50)",
                **{column: row.get(column) for column in WEATHER_COLUMNS},
                "soil_moisture_pct": None,
                "source": "Open-Meteo / ERA5 · CSV historique",
                "record_type": "weather",
                "simulated": None,
            }
        )
    return _frame(records)


def _weather_records(rows: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for row in rows:
        measurements = row["measurements"]
        if not isinstance(measurements, Mapping):
            raise ValueError("Champ measurements PostgreSQL invalide.")
        latitude = float(row["latitude"])
        longitude = float(row["longitude"])
        records.append(
            {
                "date": row["observation_date"],
                "parcel": f"ERA5 · {latitude:.2f}, {longitude:.2f}",
                **{
                    column: measurements.get(column)
                    for column in WEATHER_COLUMNS
                },
                "soil_moisture_pct": None,
                "source": (
                    f"{row['source']} / {row['model']} "
                    f"· {row['collection_mode']}"
                ),
                "record_type": "weather",
                "simulated": None,
            }
        )
    return records


def _sensor_records(rows: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for row in rows:
        simulated = row["simulated"]
        if not isinstance(simulated, bool):
            raise ValueError("Le champ simulated d'une mesure capteur doit être booléen.")
        records.append(
            {
                "date": row["timestamp_utc"],
                "parcel": str(row["parcel"]),
                "temperature_mean_c": row["air_temperature_c"],
                "air_temperature_c": row["air_temperature_c"],
                "precipitation_sum_mm": None,
                "relative_humidity_mean_pct": row["relative_humidity_pct"],
                "relative_humidity_pct": row["relative_humidity_pct"],
                "et0_fao_mm": None,
                "soil_moisture_pct": row["soil_moisture_pct"],
                "source": (
                    "Capteur simulé (PostgreSQL)"
                    if simulated
                    else "Mesure marquée non simulée · matériel non vérifié"
                ),
                "record_type": "sensor",
                "simulated": simulated,
                "sensor_id": str(row["sensor_id"]),
            }
        )
    return records


def _read_postgres(
    engine: Engine,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    with engine.connect() as connection:
        weather_rows = connection.execute(WEATHER_QUERY).mappings().all()
        weather_records = _weather_records(list(weather_rows))
        try:
            sensor_rows = connection.execute(SENSOR_QUERY).mappings().all()
        except SQLAlchemyError as error:
            return weather_records, [], f"Non disponible : {error}"
        sensor_records = _sensor_records(list(sensor_rows))
    return weather_records, sensor_records, "Disponible"


def load_dashboard_data(
    dataset_path: Path = DEFAULT_DATASET_PATH,
    *,
    environ: Mapping[str, str] | None = None,
    engine_factory: Any = create_engine,
) -> DashboardData:
    """Prefer PostgreSQL when configured and fall back transparently to CSV."""
    environment = os.environ if environ is None else environ
    missing = [
        name for name in DATABASE_VARIABLES if not environment.get(name, "").strip()
    ]
    postgres_status = "Non configuré"
    postgres_error = None
    sensor_status = "Non disponible"

    if not missing:
        engine = None
        try:
            engine = engine_factory(get_database_url(environment))
            weather_records, sensor_records, sensor_status = _read_postgres(engine)
            if weather_records:
                return DashboardData(
                    _frame(weather_records),
                    _frame(sensor_records),
                    "PostgreSQL · météo et mesures capteurs",
                    "Disponible",
                    sensor_status=sensor_status,
                )
            postgres_status = "Disponible · aucune observation météo"
            if sensor_records:
                sensor_measurements = _frame(sensor_records)
                sensor_source = " · mesures capteurs PostgreSQL"
            else:
                sensor_measurements = _empty_observations()
                sensor_source = ""
        except (SQLAlchemyError, ValueError) as error:
            postgres_status = "Indisponible"
            postgres_error = str(error)
            sensor_measurements = _empty_observations()
        finally:
            if engine is not None:
                engine.dispose()
    else:
        postgres_error = "Configuration manquante : " + ", ".join(missing)
        sensor_measurements = _empty_observations()

    try:
        observations = load_historical_data(dataset_path)
    except (OSError, pd.errors.EmptyDataError, ValueError) as error:
        details = [
            value
            for value in (postgres_error, f"CSV indisponible : {error}")
            if value
        ]
        return DashboardData(
            _empty_observations(),
            sensor_measurements,
            "Non disponible",
            postgres_status,
            "; ".join(details),
            sensor_status,
        )

    if postgres_status == "Indisponible":
        source = "CSV historique · PostgreSQL indisponible"
    elif postgres_status == "Disponible · aucune observation météo":
        source = f"CSV historique{sensor_source}"
    else:
        source = "CSV historique · PostgreSQL non configuré"
    return DashboardData(
        observations,
        sensor_measurements,
        source,
        postgres_status,
        postgres_error,
        sensor_status,
    )


def quality_summary(observations: pd.DataFrame) -> dict[str, int]:
    """Summarize missing cells and basic plausibility anomalies."""
    if observations.empty:
        return {
            "observations": 0,
            "valid_observations": 0,
            "missing_values": 0,
            "anomalous_observations": 0,
            "measured_cells": 0,
        }

    weather_rows = observations["record_type"] != "sensor"
    expected_cells = 0
    missing_values = 0
    for selected_rows, expected_columns in (
        (weather_rows, WEATHER_COLUMNS),
        (~weather_rows, (
            "temperature_mean_c",
            "relative_humidity_mean_pct",
            "soil_moisture_pct",
        )),
    ):
        row_count = int(selected_rows.sum())
        expected_cells += row_count * len(expected_columns)
        if row_count:
            missing_values += int(
                observations.loc[selected_rows, list(expected_columns)]
                .isna()
                .sum()
                .sum()
            )
    abnormal = pd.Series(False, index=observations.index)
    ranges = {
        "temperature_mean_c": (-80, 60),
        "relative_humidity_mean_pct": (0, 100),
        "soil_moisture_pct": (0, 100),
        "precipitation_sum_mm": (0, float("inf")),
        "et0_fao_mm": (0, float("inf")),
    }
    for column, (minimum, maximum) in ranges.items():
        values = observations[column]
        abnormal |= values.notna() & ((values < minimum) | (values > maximum))

    has_measurement = observations[
        [*WEATHER_COLUMNS, "soil_moisture_pct"]
    ].notna().any(axis=1)
    return {
        "observations": len(observations),
        "valid_observations": int((has_measurement & ~abnormal).sum()),
        "missing_values": missing_values,
        "anomalous_observations": int(abnormal.sum()),
        "measured_cells": expected_cells,
    }
