"""Rebuild the recorded training distribution and compare real daily weather (TMGROUP-51)."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from .config import get_database_url
from .data_drift import DriftConfig, FeatureDrift, compare_features, overall_status
from .modeling import _feature_unit
from .temporal_preprocessing import (
    FEATURE_SCHEMA_VERSION,
    load_weather_dataset,
    sha256_file,
)
from .weather_features import (
    FEATURE_COLUMNS,
    LAGS,
    WEATHER_COLUMNS,
    WINDOW_COLUMNS,
    build_weather_features,
)
from .weather_validation import EXPECTED_UNITS

DEFAULT_DATASET_PATH = Path("datasets/tmg14/weather_2021_2025.csv")
DEFAULT_METADATA_PATH = Path("models/irrigation_proxy/run_metrics.json")
TMG14_SHA256 = "5d659f935a76dd03627d75345395aa0408e4a1a4c90a60e10241a67ddb3bf7d1"
WEATHER_SOURCE = "Open-Meteo Historical Weather API"
WEATHER_MODEL = "ERA5"
WEATHER_DATA_TYPE = "gridded weather reanalysis, not parcel-level observations"
WEATHER_TIMEZONE = "Africa/Casablanca"
REQUESTED_LATITUDE = 30.3342
REQUESTED_LONGITUDE = -9.4972
REFERENCE_SOURCE = "Open-Meteo / ERA5 · TMGROUP-14 · Aït Melloul (grille 30.25, -9.50)"
WEATHER_FEATURES = {
    name: _feature_unit(name)
    for name in (
        *(f"{column}_lag_{lag}d" for column in WEATHER_COLUMNS for lag in LAGS),
        *WINDOW_COLUMNS,
    )
}

POSTGRES_QUERY = text(
    """
    SELECT observation_date, source, model, latitude, longitude, timezone,
           collection_mode, data_type, measurements, units, missing_variables
    FROM weather_measurements
    WHERE observation_date BETWEEN :start_date AND :end_date
      AND source = :source AND model = :model AND timezone = :timezone
      AND data_type = :data_type
      AND collection_mode = 'cache_replay'
      AND abs(latitude - :latitude) < 0.000001
      AND abs(longitude - :longitude) < 0.000001
    ORDER BY observation_date
    """
)


class DriftInputError(ValueError):
    """The source cannot be compared safely with the recorded model input."""


@dataclass(frozen=True)
class DriftReport:
    status: str = "UNAVAILABLE"
    reason: str | None = None
    config: DriftConfig = DriftConfig()
    model_name: str | None = None
    model_version: str | None = None
    model_source: str | None = None
    model_run_id: str | None = None
    dataset_sha256: str | None = None
    reference_source: str | None = None
    comparison_source: str | None = None
    training_start: str | None = None
    training_end: str | None = None
    reference_start: str | None = None
    reference_end: str | None = None
    comparison_window_start: str | None = None
    comparison_window_end: str | None = None
    comparison_start: str | None = None
    comparison_end: str | None = None
    reference_count: int = 0
    comparison_count: int = 0
    comparison_expected_count: int = 0
    comparison_missing_days: int = 0
    features: tuple[FeatureDrift, ...] = ()


def _mapping(value: object, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise DriftInputError(f"Métadonnées du modèle invalides : {field} absent ou invalide.")
    return value


def _day(value: object, field: str) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            result = date.fromisoformat(value)
        except ValueError:
            pass
        else:
            if value == result.isoformat():
                return result
    raise DriftInputError(f"Date invalide : {field}.")


def _train_bounds(metadata: Mapping[str, Any]) -> tuple[date, date]:
    candidates = []
    for container in (metadata.get("splits"), metadata.get("preprocessing_metadata")):
        if container is None:
            continue
        bounds = _mapping(_mapping(container, "splits").get("bounds"), "bounds")
        train = bounds.get("train")
        if not isinstance(train, (list, tuple)) or len(train) != 2:
            raise DriftInputError("Bornes du split d'entraînement absentes ou invalides.")
        candidates.append((_day(train[0], "train.start"), _day(train[1], "train.end")))
        # Reject contradictory partitions if their bounds are recorded.
        for name in ("validation", "test"):
            if name in bounds:
                other = bounds[name]
                if not isinstance(other, (list, tuple)) or len(other) != 2:
                    raise DriftInputError(f"Bornes du split {name} invalides.")
                start, end = _day(other[0], name), _day(other[1], name)
                if start > end or start <= candidates[-1][1]:
                    raise DriftInputError(f"Chevauchement ou incohérence du split {name}.")
    if not candidates or any(candidate != candidates[0] for candidate in candidates):
        raise DriftInputError("Bornes du split d'entraînement absentes ou contradictoires.")
    start, end = candidates[0]
    if start >= end:
        raise DriftInputError("Période d'entraînement invalide pour l'horizon J+1.")
    return start, end


def _train_count(metadata: Mapping[str, Any]) -> int:
    candidates = []
    splits = metadata.get("splits") or {}
    preprocessing = metadata.get("preprocessing_metadata") or {}
    for counts in (
        splits.get("rows"),
        preprocessing.get("partition_counts"),
        metadata.get("sample_count"),
    ):
        if counts is not None:
            candidates.append(_mapping(counts, "effectifs").get("train"))
    if (
        not candidates
        or any(type(count) is not int or count <= 0 for count in candidates)
        or any(count != candidates[0] for count in candidates)
    ):
        raise DriftInputError("Effectif du split d'entraînement absent ou contradictoire.")
    return candidates[0]


def _validate_schema(metadata: Mapping[str, Any]) -> int:
    expected_schema = [
        {
            "name": name,
            "type": "category" if name == "season" else "number",
            "unit": _feature_unit(name),
        }
        for name in FEATURE_COLUMNS
    ]
    schema = metadata.get("feature_schema")
    if metadata.get("feature_schema_version") != FEATURE_SCHEMA_VERSION or schema != expected_schema:
        raise DriftInputError("Schéma ou unités des features du modèle incompatibles.")
    generation = _mapping(metadata.get("feature_generation"), "feature_generation")
    for field, expected in (
        ("implementation", "TMGROUP-16 weather_features"),
        ("preprocessing_implementation", "TMGROUP-17 temporal_preprocessing"),
    ):
        if generation.get(field, expected) != expected:
            raise DriftInputError(f"Implémentation des features incompatible : {field}.")
    horizon, delay = generation.get("horizon_days"), generation.get("availability_delay_days")
    if type(horizon) is not int or horizon != 1 or type(delay) is not int or delay < 0:
        raise DriftInputError("Horizon ou délai de disponibilité des features incompatible.")
    preprocessing = metadata.get("preprocessing_metadata")
    if preprocessing is not None:
        for field, expected in (
            ("feature_schema_version", FEATURE_SCHEMA_VERSION),
            ("feature_names", list(FEATURE_COLUMNS)),
            ("horizon_days", horizon),
            ("availability_delay_days", delay),
        ):
            if preprocessing.get(field, expected) != expected:
                raise DriftInputError(f"Métadonnées de preprocessing contradictoires : {field}.")
    return delay


def _model_provenance(metadata: Mapping[str, Any], digest: str) -> tuple[str, str, str | None]:
    name = metadata.get("selected_model")
    seed = metadata.get("seed")
    if not isinstance(name, str) or not name.strip() or type(seed) is not int:
        raise DriftInputError("Identité ou seed du modèle entraîné absente.")
    mlflow = metadata.get("mlflow")
    runs = mlflow.get("runs") if isinstance(mlflow, Mapping) else None
    run = runs.get(name) if isinstance(runs, Mapping) else None
    run_id = run.get("run_id") if isinstance(run, Mapping) else None
    return name, f"local-{digest[:12]}-{seed}", run_id if isinstance(run_id, str) else None


def _load_training_snapshot(
    path: Path, metadata: Mapping[str, Any],
) -> tuple[list[dict[str, object]], str, str]:
    info = _mapping(metadata.get("input"), "input")
    digest = sha256_file(path)
    if info.get("sha256") != digest:
        raise DriftInputError("Empreinte SHA-256 du CSV différente de celle de l'entraînement.")
    preprocessing = metadata.get("preprocessing_metadata")
    if preprocessing is not None and preprocessing.get("source_sha256", digest) != digest:
        raise DriftInputError("Empreinte de preprocessing contradictoire.")
    rows = load_weather_dataset(path)
    for field, expected in (
        ("rows", len(rows)),
        ("date_start", rows[0]["date"].isoformat()),
        ("date_end", rows[-1]["date"].isoformat()),
    ):
        if info.get(field, expected) != expected:
            raise DriftInputError(f"Métadonnées du CSV contradictoires : {field}.")
    origin = info.get("origin") or info.get("path")
    if not isinstance(origin, str) or not origin.strip():
        raise DriftInputError("Provenance du CSV d'entraînement absente.")
    source = REFERENCE_SOURCE if digest == TMG14_SHA256 else f"CSV d'entraînement · {origin}"
    return rows, digest, source


def _feature_frame(
    rows: list[dict[str, Any]], issue_dates: list[date], delay: int, source: str,
) -> pd.DataFrame:
    features = build_weather_features(
        rows, issue_dates, weather_source=source, availability_delay_days=delay,
    )
    return pd.DataFrame.from_records(features, columns=["issue_date", *WEATHER_FEATURES])


def _postgres_records(
    rows: list[Mapping[str, Any]], start: date, end: date,
) -> list[dict[str, Any]]:
    records = []
    seen: set[date] = set()
    for row in rows:
        day = _day(row.get("observation_date"), "observation_date PostgreSQL")
        if not start <= day <= end:
            raise DriftInputError("Observation PostgreSQL en dehors de la période autorisée.")
        if day in seen:
            raise DriftInputError(f"Date météo PostgreSQL dupliquée : {day}.")
        seen.add(day)
        compatible = (
            row.get("source") == WEATHER_SOURCE
            and row.get("model") == WEATHER_MODEL
            and row.get("timezone") == WEATHER_TIMEZONE
            and row.get("collection_mode") == "cache_replay"
            and row.get("data_type") == WEATHER_DATA_TYPE
            and math.isclose(row["latitude"], REQUESTED_LATITUDE, abs_tol=0.000001, rel_tol=0)
            and math.isclose(row["longitude"], REQUESTED_LONGITUDE, abs_tol=0.000001, rel_tol=0)
        )
        if not compatible:
            raise DriftInputError("Source, point météo, fuseau ou mode de collecte PostgreSQL incompatibles.")
        units, measurements = row.get("units"), row.get("measurements")
        missing = row.get("missing_variables")
        if (
            not isinstance(units, Mapping)
            or not isinstance(measurements, Mapping)
            or not isinstance(missing, list)
        ):
            raise DriftInputError("Mesures, unités ou liste des valeurs manquantes PostgreSQL invalides.")
        record: dict[str, Any] = {"date": day}
        for name in WEATHER_COLUMNS:
            if units.get(name) != EXPECTED_UNITS[name]:
                raise DriftInputError(f"Unité PostgreSQL incompatible pour {name}.")
            value = measurements.get(name)
            incomplete_humidity = (
                name == "relative_humidity_mean_pct"
                and measurements.get("relative_humidity_hours_missing") != 0
            )
            if name in missing or value is None or incomplete_humidity:
                value = None
            elif type(value) not in (int, float) or not math.isfinite(value):
                raise DriftInputError(f"Valeur PostgreSQL invalide pour {name}.")
            elif (name == "relative_humidity_mean_pct" and not 0 <= value <= 100) or (
                name in ("precipitation_sum_mm", "et0_fao_mm") and value < 0
            ):
                raise DriftInputError(f"Valeur PostgreSQL hors limites pour {name}.")
            record[name] = value
        records.append(record)
    return sorted(records, key=lambda row: row["date"])


def _load_postgres(
    start: date,
    end: date,
    environ: Mapping[str, str] | None,
    engine_factory: Any,
) -> list[dict[str, Any]]:
    engine = None
    try:
        engine = engine_factory(get_database_url(environ), connect_args={"connect_timeout": 3})
        with engine.connect() as connection:
            rows = connection.execute(
                POSTGRES_QUERY,
                {
                    "start_date": start,
                    "end_date": end,
                    "source": WEATHER_SOURCE,
                    "model": WEATHER_MODEL,
                    "timezone": WEATHER_TIMEZONE,
                    "data_type": WEATHER_DATA_TYPE,
                    "latitude": REQUESTED_LATITUDE,
                    "longitude": REQUESTED_LONGITUDE,
                },
            ).mappings().all()
            return _postgres_records(list(rows), start, end)
    except SQLAlchemyError as error:
        raise DriftInputError(f"PostgreSQL indisponible ({type(error).__name__}).") from None
    finally:
        if engine is not None:
            engine.dispose()


def build_drift_report(
    dataset_path: Path,
    metadata: Mapping[str, Any] | None,
    *,
    source: str = "historical",
    config: DriftConfig = DriftConfig(),
    end_date: date | None = None,
    as_of: date | None = None,
    environ: Mapping[str, str] | None = None,
    engine_factory: Any = create_engine,
) -> DriftReport:
    """Compare the pre-imputation weather features of the recorded training snapshot.

    ``as_of`` is the local calendar day; only complete preceding days are eligible.
    The historical default ends on the latest eligible snapshot day. PostgreSQL
    defaults to yesterday and never falls back to CSV. All reported dates are ISO dates.
    """
    report = DriftReport(config=config)
    if metadata is None:
        return replace(report, reason="Métadonnées du modèle d'entraînement absentes.")
    try:
        metadata = _mapping(metadata, "racine")
        today = datetime.now(ZoneInfo(WEATHER_TIMEZONE)).date()
        completed_day = min(as_of or today, today) - timedelta(days=1)
        train_start, train_end = _train_bounds(metadata)
        if train_end > completed_day:
            raise DriftInputError("La période d'entraînement contient des dates futures ou incomplètes.")
        train_count = _train_count(metadata)
        delay = _validate_schema(metadata)
        weather_rows, digest, reference_source = _load_training_snapshot(dataset_path, metadata)
        name, version, run_id = _model_provenance(metadata, digest)
        report = replace(
            report,
            model_name=name,
            model_version=version,
            model_run_id=run_id,
            model_source="local_training · métadonnées d'entraînement enregistrées",
            dataset_sha256=digest,
            reference_source=reference_source,
            training_start=train_start.isoformat(),
            training_end=train_end.isoformat(),
        )
        dates = [row["date"] for row in weather_rows if train_start <= row["date"] < train_end]
        available_dates = {row["date"] for row in weather_rows}
        if len(dates) != train_count or any(
            day + timedelta(days=1) not in available_dates for day in dates
        ):
            raise DriftInputError("Le nombre d'exemples J+1 reconstruits diffère de l'entraînement enregistré.")
        reference = _feature_frame(
            [row for row in weather_rows if row["date"] <= train_end], dates, delay, reference_source,
        )
        report = replace(
            report,
            reference_start=dates[0].isoformat(),
            reference_end=dates[-1].isoformat(),
            reference_count=len(dates),
        )

        if source == "historical":
            comparison_source = f"Rejeu historique · {reference_source}"
            default_end = min(weather_rows[-1]["date"], completed_day)
        elif source == "postgres":
            comparison_source = "PostgreSQL · Open-Meteo / ERA5 · cache_replay (rejeu historique)"
            if digest != TMG14_SHA256:
                raise DriftInputError("Le point et les unités du CSV d'entraînement ne sont pas documentés pour la comparaison PostgreSQL.")
            default_end = completed_day
        else:
            raise DriftInputError("Source de comparaison inconnue.")
        report = replace(report, comparison_source=comparison_source)
        window_end = default_end if end_date is None else _day(end_date, "fin de comparaison")
        if window_end > completed_day:
            raise DriftInputError("La fenêtre de comparaison contient des dates futures ou incomplètes.")
        if source == "historical" and window_end > weather_rows[-1]["date"]:
            raise DriftInputError("La fin de comparaison dépasse le snapshot historique disponible.")
        window_start = window_end - timedelta(days=config.window_days - 1)
        report = replace(
            report,
            comparison_window_start=window_start.isoformat(),
            comparison_window_end=window_end.isoformat(),
            comparison_expected_count=config.window_days,
            comparison_missing_days=config.window_days,
        )
        if window_start <= train_end:
            raise DriftInputError("Chevauchement temporel interdit avec le split d'entraînement.")
        # Lag/window context may precede the comparison period, but must remain disjoint from train.
        warmup_start = max(window_start - timedelta(days=max(LAGS)), train_end + timedelta(days=1))
        if source == "historical":
            comparison_rows = [row for row in weather_rows if warmup_start <= row["date"] <= window_end]
        else:
            comparison_rows = _load_postgres(warmup_start, window_end, environ, engine_factory)
        issue_dates = [row["date"] for row in comparison_rows if window_start <= row["date"] <= window_end]
        comparison = _feature_frame(comparison_rows, issue_dates, delay, comparison_source)
        features = compare_features(reference, comparison, WEATHER_FEATURES, config)
        status = overall_status(features)
        reason = None
        if not issue_dates:
            reason = "Aucune observation météo compatible dans la fenêtre de comparaison."
        elif status == "UNAVAILABLE":
            reason = "Couverture insuffisante pour conclure sur la dérive globale."
        return replace(
            report,
            status=status,
            reason=reason,
            comparison_start=issue_dates[0].isoformat() if issue_dates else None,
            comparison_end=issue_dates[-1].isoformat() if issue_dates else None,
            comparison_count=len(issue_dates),
            comparison_missing_days=config.window_days - len(issue_dates),
            features=features,
        )
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
        return replace(report, reason=str(error))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH)
    parser.add_argument("--metadata", type=Path, default=DEFAULT_METADATA_PATH)
    parser.add_argument("--source", choices=("historical", "postgres"), default="historical")
    parser.add_argument("--window-days", type=int, default=30)
    parser.add_argument("--end-date", type=date.fromisoformat, help="Date de fin inclusive (AAAA-MM-JJ)")
    parser.add_argument("--warning-threshold", type=float, default=0.10)
    parser.add_argument("--drift-threshold", type=float, default=0.25)
    parser.add_argument("--min-observations", type=int, default=20)
    parser.add_argument("--bins", type=int, default=10)
    parser.add_argument("--output", type=Path, help="Exporter également le rapport JSON")
    arguments = parser.parse_args(argv)
    try:
        config = DriftConfig(
            window_days=arguments.window_days,
            warning_threshold=arguments.warning_threshold,
            drift_threshold=arguments.drift_threshold,
            min_observations=arguments.min_observations,
            bins=arguments.bins,
        )
    except ValueError as error:
        parser.error(str(error))
    try:
        metadata = json.loads(arguments.metadata.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        report = DriftReport(config=config, reason=f"Métadonnées du modèle indisponibles : {error}")
    else:
        report = build_drift_report(
            arguments.dataset,
            metadata,
            source=arguments.source,
            config=config,
            end_date=arguments.end_date,
        )
    payload = json.dumps(asdict(report), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if arguments.output:
        arguments.output.write_text(payload, encoding="utf-8")
    print(payload, end="")
    return int(report.status == "UNAVAILABLE")


if __name__ == "__main__":
    raise SystemExit(main())
