"""Low-memory helpers for the daily Airflow weather pipeline."""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping

from .weather_collect import (
    OUTPUT_FIELDS,
    collect_weather,
)
from .weather_features import OUTPUT_COLUMNS, build_weather_features
from .weather_validation import (
    EXPECTED_UNITS,
    WeatherValidationError,
    validate_measurements,
)


class DataOpsError(ValueError):
    """Invalid source, configuration, or pipeline output."""


class DataQualityError(DataOpsError):
    """Weather observations rejected by the project's quality rules."""

    def __init__(self, rejected_rows: int, errors: list[str]):
        self.rejected_rows = rejected_rows
        self.errors = tuple(errors)
        details = "; ".join(errors)
        super().__init__(f"{rejected_rows} ligne(s) rejetée(s) : {details}")


DEFAULT_STUDY_AREA_LATITUDE = 30.3342
DEFAULT_STUDY_AREA_LONGITUDE = -9.4972

CLEAN_WEATHER_COLUMNS = (
    "date",
    "temperature_mean_c",
    "precipitation_sum_mm",
    "relative_humidity_mean_pct",
    "et0_fao_mm",
)


ERA5_MIN_AGE_DAYS = 7


def era5_historical_plan(issue_date: date, reference_date: date) -> dict[str, Any]:
    """Reject windows too recent for the historical-only ERA5 source."""
    age_days = (reference_date - issue_date).days
    if age_days < ERA5_MIN_AGE_DAYS:
        raise DataOpsError(
            f"ERA5 historique indisponible selon la règle de fraîcheur pour J={issue_date} "
            f"(jour de référence {reference_date}, âge {age_days} j, "
            f"minimum {ERA5_MIN_AGE_DAYS} j). "
            "Utiliser un issue_date historique explicite. Aucune ligne J+1 ne sera écrite."
        )
    return {
        "availability_mode": "era5_historical",
        "availability_reference_date": reference_date.isoformat(),
        "era5_min_age_days": ERA5_MIN_AGE_DAYS,
        "last_observation_age_days": age_days,
    }


def collect_weather_for_issue(
    issue_date: date,
    cache_dir: Path,
    *,
    latitude: float = DEFAULT_STUDY_AREA_LATITUDE,
    longitude: float = DEFAULT_STUDY_AREA_LONGITUDE,
    offline: bool = False,
) -> dict[str, Any]:
    """Fetch or replay the eight daily records needed for a J-to-J+1 forecast."""
    if type(issue_date) is not date:
        raise DataOpsError("issue_date doit être une date.")
    if type(offline) is not bool:
        raise DataOpsError("offline doit être un booléen.")

    start_date = issue_date - timedelta(days=7)
    result = collect_weather(
        latitude,
        longitude,
        start_date.isoformat(),
        issue_date.isoformat(),
        cache_dir,
        offline=offline,
    )

    metadata = _read_json(result.metadata_path)
    return {
        "csv_path": str(result.csv_path),
        "metadata_path": str(result.metadata_path),
        "row_count": result.row_count,
        "period_start": result.period_start,
        "period_end": result.period_end,
        "offline": result.offline,
        "source": metadata.get("source"),
        "model": metadata.get("model"),
        "data_type": metadata.get("data_type"),
        "sha256": metadata.get("sha256"),
        "request_fingerprint": metadata.get("request_fingerprint"),
    }


def calculate_duration_seconds(
    started_at: datetime | str | None,
    finished_at: datetime,
) -> float | None:
    """Return elapsed wall-clock time between timezone-aware execution timestamps."""
    if started_at is None:
        return None
    if isinstance(started_at, str):
        try:
            started_at = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DataOpsError("L'horodatage de début d'exécution est invalide.") from exc
    if started_at.tzinfo is None or finished_at.tzinfo is None:
        raise DataOpsError("Les horodatages d'exécution doivent inclure leur fuseau.")

    elapsed = (
        finished_at.astimezone(timezone.utc)
        - started_at.astimezone(timezone.utc)
    ).total_seconds()
    if elapsed < 0:
        raise DataOpsError("La fin d'exécution précède son début.")
    return round(elapsed, 3)


def load_weather_source(
    source: Mapping[str, Any],
    issue_date: date,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Read the cached CSV and verify its schema, period, and raw-response hash."""
    csv_path = Path(str(source["csv_path"]))
    metadata_path = Path(str(source["metadata_path"]))
    metadata = _read_json(metadata_path)

    expected_period = {
        "start_date": (issue_date - timedelta(days=7)).isoformat(),
        "end_date": issue_date.isoformat(),
    }
    if metadata.get("requested_period") != expected_period:
        raise DataOpsError("La période des métadonnées ne correspond pas au run.")
    if metadata.get("returned_period") != expected_period:
        raise DataOpsError("La période retournée par la source est incomplète.")
    if not isinstance(metadata.get("source"), str) or not metadata["source"]:
        raise DataOpsError("La provenance de la source est absente.")
    if not isinstance(metadata.get("model"), str) or not metadata["model"]:
        raise DataOpsError("Le modèle météo de la source est absent.")
    if not isinstance(metadata.get("data_type"), str) or not metadata["data_type"]:
        raise DataOpsError("Le type des données météo est absent.")

    units = metadata.get("units")
    if not isinstance(units, dict) or any(
        units.get(field) != unit for field, unit in EXPECTED_UNITS.items()
    ):
        raise DataOpsError("Les unités de la source ne correspondent pas au schéma.")

    checksum = metadata.get("sha256")
    response_path = metadata_path.parent / "response.json"
    if not isinstance(checksum, str) or _sha256_file(response_path) != checksum:
        raise DataOpsError("Le checksum de la réponse météo ne correspond pas.")

    try:
        with csv_path.open(encoding="utf-8-sig", newline="") as source_file:
            reader = csv.DictReader(source_file)
            fieldnames = reader.fieldnames or []
            if len(fieldnames) != len(set(fieldnames)) or set(fieldnames) != set(
                OUTPUT_FIELDS
            ):
                raise DataOpsError("Le schéma du CSV météo est invalide.")
            rows = list(reader)
    except OSError as exc:
        raise DataOpsError(f"Impossible de lire le CSV météo {csv_path}: {exc}") from exc

    if len(rows) != 8:
        raise DataOpsError(
            f"Le CSV météo doit contenir 8 observations, reçu : {len(rows)}."
        )
    return rows, metadata


def validate_weather_rows(
    rows: list[Mapping[str, str]],
    metadata: Mapping[str, Any],
    issue_date: date,
) -> list[dict[str, Any]]:
    """Apply TMGROUP-39 measurement rules to the complete daily input window."""
    expected_dates = [
        issue_date - timedelta(days=lag) for lag in range(7, -1, -1)
    ]
    errors: list[str] = []
    rejected_indexes: set[int] = set()
    observed_dates: list[date | None] = []
    valid_rows: list[dict[str, Any]] = []
    units = metadata.get("units")

    for index, row in enumerate(rows):
        line_number = index + 2
        row_errors: list[str] = []
        try:
            observation_date = date.fromisoformat(row.get("date", ""))
        except ValueError:
            observation_date = None
            row_errors.append(f"ligne {line_number}: date invalide")
        observed_dates.append(observation_date)

        missing_variables = row.get("missing_variables", "")
        if missing_variables:
            row_errors.append(
                f"ligne {line_number}: valeurs manquantes ({missing_variables})"
            )

        measurements: dict[str, float | None] = {}
        for field in EXPECTED_UNITS:
            raw_value = row.get(field, "")
            try:
                measurements[field] = (
                    None if raw_value == "" else float(raw_value)
                )
            except (TypeError, ValueError):
                measurements[field] = None
                row_errors.append(f"ligne {line_number}: {field} non numérique")

        cleaned: dict[str, float] = {}
        if not row_errors:
            try:
                cleaned = validate_measurements(measurements, units)
                if cleaned["relative_humidity_hours_missing"] != 0:
                    raise WeatherValidationError(
                        "La série horaire d'humidité est incomplète."
                    )
            except WeatherValidationError as exc:
                row_errors.append(f"ligne {line_number}: {exc}")

        if row_errors:
            rejected_indexes.add(index)
            errors.extend(row_errors)
            continue

        if observation_date is not None:
            valid_rows.append(
                {
                    "date": observation_date.isoformat(),
                    "temperature_mean_c": cleaned["temperature_mean_c"],
                    "temperature_max_c": cleaned["temperature_max_c"],
                    "temperature_min_c": cleaned["temperature_min_c"],
                    "precipitation_sum_mm": cleaned["precipitation_sum_mm"],
                    "wind_speed_max_kmh": cleaned["wind_speed_max_kmh"],
                    "shortwave_radiation_sum_mj_m2": cleaned[
                        "shortwave_radiation_sum_mj_m2"
                    ],
                    "relative_humidity_mean_pct": cleaned[
                        "relative_humidity_mean_pct"
                    ],
                    "et0_fao_mm": cleaned["et0_fao_mm"],
                    "relative_humidity_hours_missing": cleaned[
                        "relative_humidity_hours_missing"
                    ],
                }
            )

    if observed_dates != expected_dates:
        errors.append("Les dates doivent être uniques, ordonnées et quotidiennes.")
        rejected_indexes.update(
            index
            for index, (observed, expected) in enumerate(
                zip(observed_dates, expected_dates)
            )
            if observed != expected
        )
    if len(rows) != len(expected_dates):
        errors.append(
            f"8 observations attendues, {len(rows)} observation(s) reçue(s)."
        )

    if errors:
        rejected_rows = max(
            len(rejected_indexes),
            abs(len(expected_dates) - len(rows)),
            1,
        )
        raise DataQualityError(rejected_rows, errors)
    return valid_rows


def clean_weather_rows(
    rows: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Project validated measurements onto the causal feature input schema."""
    for index, row in enumerate(rows, start=1):
        missing = [column for column in CLEAN_WEATHER_COLUMNS if column not in row]
        if missing:
            raise DataOpsError(
                f"Ligne validée {index} sans colonne(s): {', '.join(missing)}."
            )
    return [
        {column: row[column] for column in CLEAN_WEATHER_COLUMNS}
        for row in rows
    ]


def build_daily_features(
    rows: list[Mapping[str, Any]],
    issue_date: date,
    metadata: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the J+1 feature row using the project's causal feature builder."""
    if not rows or any(date.fromisoformat(str(row["date"])) > issue_date for row in rows):
        raise DataOpsError("Les features ne peuvent utiliser une date future.")

    weather_source = f"{metadata['source']} ({metadata['model']})"
    feature_rows = list(
        build_weather_features(
            rows,
            [issue_date],
            weather_source=weather_source,
            availability_delay_days=0,
        )
    )
    if len(feature_rows) != 1:
        raise DataOpsError("Le constructeur doit produire exactement une ligne.")
    feature = feature_rows[0]
    if feature["target_date"] != issue_date + timedelta(days=1):
        raise DataOpsError("La cible doit correspondre à J+1.")
    return feature


def save_daily_features(
    feature: Mapping[str, Any],
    output_dir: Path,
) -> Path:
    """Atomically replace the date-partitioned CSV, making reruns idempotent."""
    required = set(OUTPUT_COLUMNS)
    if not required.issubset(feature):
        missing = sorted(required - set(feature))
        raise DataOpsError("Colonnes de features manquantes: " + ", ".join(missing))

    issue_date = _feature_date(feature, "issue_date")
    target_date = _feature_date(feature, "target_date")
    if target_date != issue_date + timedelta(days=1):
        raise DataOpsError("Le fichier de sortie doit cibler exactement J+1.")

    output_path = output_dir / "datasets" / f"weather_features_{issue_date}.csv"
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=OUTPUT_COLUMNS)
    writer.writeheader()
    writer.writerow(feature)
    _atomic_write(output_path, buffer.getvalue().encode("utf-8"))
    return output_path


def write_execution_report(
    report: Mapping[str, Any],
    output_dir: Path,
    issue_date: date,
    run_id: str,
) -> Path:
    """Atomically write a run-scoped JSON report."""
    safe_run_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", run_id)
    if not safe_run_id:
        raise DataOpsError("run_id ne peut pas être vide.")
    report_path = (
        output_dir
        / "reports"
        / "irrigation_daily_dataops"
        / f"{issue_date}__{safe_run_id}.json"
    )
    payload = json.dumps(
        report,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    )
    _atomic_write(report_path, (payload + "\n").encode("utf-8"))
    return report_path


def _feature_date(feature: Mapping[str, Any], field: str) -> date:
    value = feature[field]
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise DataOpsError(f"La colonne {field} n'est pas une date valide.") from exc


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DataOpsError(f"Impossible de lire les métadonnées {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise DataOpsError(f"Les métadonnées {path} doivent être un objet JSON.")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise DataOpsError(f"Impossible de vérifier le checksum {path}: {exc}") from exc
    return digest.hexdigest()


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
            temporary_file.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(temporary_file.fileno(), 0o644)
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
