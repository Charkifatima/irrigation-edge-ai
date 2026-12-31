"""Collecte journalière de météo historique Open-Meteo pour l'irrigation."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ENDPOINT = "https://archive-api.open-meteo.com/v1/archive"
DOCUMENTATION_URL = "https://open-meteo.com/en/docs/historical-weather-api"
DEFAULT_OUTPUT_DIR = Path("data/raw/open_meteo")
DEMO_LATITUDE = 33.5731
DEMO_LONGITUDE = -7.5898
DEFAULT_TIMEOUT_SECONDS = 20
DEFAULT_MAX_ATTEMPTS = 3
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DAILY_FIELDS = {
    "temperature_mean_c": "temperature_2m_mean",
    "temperature_max_c": "temperature_2m_max",
    "temperature_min_c": "temperature_2m_min",
    "precipitation_sum_mm": "precipitation_sum",
    "wind_speed_max_kmh": "wind_speed_10m_max",
    "shortwave_radiation_sum_mj_m2": "shortwave_radiation_sum",
    "et0_fao_mm": "et0_fao_evapotranspiration",
}
DAILY_UNITS = {
    "temperature_2m_mean": "°C",
    "temperature_2m_max": "°C",
    "temperature_2m_min": "°C",
    "precipitation_sum": "mm",
    "wind_speed_10m_max": "km/h",
    "shortwave_radiation_sum": "MJ/m²",
    "et0_fao_evapotranspiration": "mm",
}
OUTPUT_FIELDS = (
    "date",
    *DAILY_FIELDS,
    "relative_humidity_mean_pct",
    "relative_humidity_hours_missing",
    "missing_variables",
)


class WeatherCollectionError(Exception):
    """Erreur lisible de validation, d'accès réseau ou de cache météo."""


@dataclass(frozen=True)
class CollectionResult:
    raw_json_path: Path
    csv_path: Path
    metadata_path: Path
    row_count: int
    period_start: str
    period_end: str
    missing_counts: dict[str, int]
    offline: bool


def _coordinate(value: float, name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        raise WeatherCollectionError(f"{name} doit être un nombre fini.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise WeatherCollectionError(f"{name} doit être un nombre fini.") from exc
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise WeatherCollectionError(
            f"{name} doit être compris entre {minimum:g} et {maximum:g}."
        )
    return number


def _iso_date(value: str, name: str) -> date:
    if not isinstance(value, str) or not _DATE_PATTERN.fullmatch(value):
        raise WeatherCollectionError(f"{name} doit respecter le format AAAA-MM-JJ.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise WeatherCollectionError(f"{name} n'est pas une date valide.") from exc


def _request_parameters(
    latitude: float, longitude: float, start_date: str, end_date: str
) -> tuple[dict[str, str], date, date, float, float]:
    checked_latitude = _coordinate(latitude, "latitude", -90, 90)
    checked_longitude = _coordinate(longitude, "longitude", -180, 180)
    start = _iso_date(start_date, "La date de début")
    end = _iso_date(end_date, "La date de fin")
    if start > end:
        raise WeatherCollectionError(
            "La date de début doit être antérieure ou égale à la date de fin."
        )
    if end > date.today():
        raise WeatherCollectionError(
            "La date de fin ne peut pas être dans le futur pour une collecte historique."
        )

    parameters = {
        "latitude": str(checked_latitude),
        "longitude": str(checked_longitude),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": ",".join(DAILY_FIELDS.values()),
        "hourly": "relative_humidity_2m",
        "timezone": "auto",
        "temperature_unit": "celsius",
        "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
        "models": "era5",
    }
    return parameters, start, end, checked_latitude, checked_longitude


def _request_fingerprint(parameters: dict[str, str]) -> str:
    identity = json.dumps(
        {"endpoint": ENDPOINT, "parameters": parameters},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(identity).hexdigest()


def _cache_paths(output_dir: Path, fingerprint: str) -> tuple[Path, Path, Path]:
    cache_dir = output_dir / f"open-meteo-{fingerprint[:16]}"
    return (
        cache_dir / "response.json",
        cache_dir / "weather.csv",
        cache_dir / "metadata.json",
    )


def _retry_after_seconds(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        delay = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    if not math.isfinite(delay):
        return None
    return max(0.0, delay)


def _fetch_response(
    parameters: dict[str, str],
    timeout: float,
    max_attempts: int,
    sleeper: Callable[[float], None],
) -> bytes:
    url = f"{ENDPOINT}?{urlencode(parameters)}"
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "irrigation-edge-ai/0.1.0",
        },
    )
    for attempt in range(max_attempts):
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.read()
        except HTTPError as exc:
            status = exc.code
            reason = exc.reason
            headers = exc.headers
            exc.close()
            transient = status == 429 or 500 <= status <= 599
            if not transient:
                raise WeatherCollectionError(
                    f"Open-Meteo a refusé la requête (HTTP {status}: {reason})."
                ) from exc
            if attempt + 1 == max_attempts:
                raise WeatherCollectionError(
                    f"Open-Meteo répond HTTP {status} après {max_attempts} tentatives."
                ) from exc
            retry_after = _retry_after_seconds(headers.get("Retry-After"))
            sleeper(retry_after if retry_after is not None else 2**attempt)
        except (URLError, TimeoutError, socket.timeout, ConnectionError) as exc:
            if attempt + 1 == max_attempts:
                raise WeatherCollectionError(
                    f"Échec réseau après {max_attempts} tentatives : {exc}."
                ) from exc
            sleeper(2**attempt)
    raise WeatherCollectionError("La requête météo a échoué sans réponse.")


def _number(value: Any, label: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WeatherCollectionError(f"La valeur {label} n'est pas numérique ou nulle.")
    number = float(value)
    if not math.isfinite(number):
        raise WeatherCollectionError(f"La valeur {label} n'est pas finie.")
    return number


def _response_object(raw_response: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw_response)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise WeatherCollectionError("La réponse Open-Meteo n'est pas un JSON valide.") from exc
    if not isinstance(payload, dict):
        raise WeatherCollectionError("La réponse Open-Meteo doit être un objet JSON.")
    return payload


def _validate_response(
    payload: dict[str, Any], start: date, end: date
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    daily = payload.get("daily")
    daily_units = payload.get("daily_units")
    hourly = payload.get("hourly")
    hourly_units = payload.get("hourly_units")
    if not all(
        isinstance(section, dict)
        for section in (daily, daily_units, hourly, hourly_units)
    ):
        raise WeatherCollectionError(
            "La réponse est incomplète : daily, daily_units, hourly ou hourly_units absent."
        )
    if daily_units.get("time") != "iso8601":
        raise WeatherCollectionError("L'unité du champ daily.time est inattendue.")
    if hourly_units.get("time") != "iso8601":
        raise WeatherCollectionError("L'unité du champ hourly.time est inattendue.")
    for variable, expected_unit in DAILY_UNITS.items():
        if daily_units.get(variable) != expected_unit:
            raise WeatherCollectionError(
                f"Unité inattendue pour {variable}: {daily_units.get(variable)!r} "
                f"(attendu {expected_unit!r})."
            )
    if hourly_units.get("relative_humidity_2m") != "%":
        raise WeatherCollectionError(
            "L'unité de relative_humidity_2m doit être exprimée en pourcentage."
        )

    daily_times = daily.get("time")
    if not isinstance(daily_times, list) or not daily_times:
        raise WeatherCollectionError("La réponse ne contient pas de dates journalières.")
    daily_dates = [_iso_date(item, "Une date retournée") for item in daily_times]
    expected_dates = [
        date.fromordinal(day_number)
        for day_number in range(start.toordinal(), end.toordinal() + 1)
    ]
    if daily_dates != expected_dates:
        raise WeatherCollectionError(
            "La période journalière retournée est absente, incomplète ou désordonnée."
        )

    daily_values: dict[str, list[float | None]] = {}
    for variable in DAILY_FIELDS.values():
        values = daily.get(variable)
        if not isinstance(values, list) or len(values) != len(daily_dates):
            raise WeatherCollectionError(
                f"La série journalière {variable} a une longueur invalide."
            )
        daily_values[variable] = [
            _number(value, f"{variable}[{index}]")
            for index, value in enumerate(values)
        ]

    hourly_times = hourly.get("time")
    humidity_values = hourly.get("relative_humidity_2m")
    if (
        not isinstance(hourly_times, list)
        or not isinstance(humidity_values, list)
        or len(hourly_times) != len(humidity_values)
    ):
        raise WeatherCollectionError(
            "La série horaire d'humidité et ses dates ont des longueurs différentes."
        )
    if not hourly_times:
        raise WeatherCollectionError("La réponse ne contient pas de dates horaires.")

    humidity_by_date: dict[date, list[float | None]] = {}
    previous_time: str | None = None
    for index, (timestamp, humidity) in enumerate(
        zip(hourly_times, humidity_values, strict=True)
    ):
        if not isinstance(timestamp, str) or "T" not in timestamp:
            raise WeatherCollectionError("Une date horaire retournée est mal formée.")
        if previous_time is not None and timestamp <= previous_time:
            raise WeatherCollectionError(
                "Les dates horaires retournées ne sont pas strictement croissantes."
            )
        previous_time = timestamp
        try:
            datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise WeatherCollectionError("Une date horaire retournée est invalide.") from exc
        day = _iso_date(timestamp.split("T", maxsplit=1)[0], "Une date horaire")
        if not start <= day <= end:
            raise WeatherCollectionError(
                "Une date horaire retournée est hors de la période demandée."
            )
        humidity_by_date.setdefault(day, []).append(
            _number(humidity, f"relative_humidity_2m[{index}]")
        )

    rows: list[dict[str, Any]] = []
    for index, day in enumerate(daily_dates):
        row: dict[str, Any] = {"date": day.isoformat()}
        for output_field, api_field in DAILY_FIELDS.items():
            row[output_field] = daily_values[api_field][index]

        day_humidity = humidity_by_date.get(day, [])
        valid_humidity = [value for value in day_humidity if value is not None]
        missing_hours = max(0, 24 - len(day_humidity)) + sum(
            value is None for value in day_humidity
        )
        row["relative_humidity_hours_missing"] = missing_hours
        row["relative_humidity_mean_pct"] = (
            round(sum(valid_humidity) / len(valid_humidity), 3)
            if valid_humidity
            else None
        )

        missing = [
            field
            for field in (*DAILY_FIELDS, "relative_humidity_mean_pct")
            if row[field] is None
        ]
        if missing_hours and valid_humidity:
            missing.append("relative_humidity_mean_pct_partial")
        row["missing_variables"] = ";".join(missing)
        rows.append(row)

    returned_latitude = _number(payload.get("latitude"), "latitude retournée")
    returned_longitude = _number(payload.get("longitude"), "longitude retournée")
    if returned_latitude is None or returned_longitude is None:
        raise WeatherCollectionError("Les coordonnées de la grille sont absentes.")
    if not -90 <= returned_latitude <= 90 or not -180 <= returned_longitude <= 180:
        raise WeatherCollectionError("Les coordonnées de la grille sont hors limites.")
    timezone_name = payload.get("timezone")
    if not isinstance(timezone_name, str) or not timezone_name:
        raise WeatherCollectionError("Le fuseau horaire retourné est absent.")

    response_metadata = {
        "returned_coordinates": {
            "latitude": returned_latitude,
            "longitude": returned_longitude,
            "elevation_m": _number(payload.get("elevation"), "altitude retournée"),
        },
        "timezone": timezone_name,
        "timezone_abbreviation": payload.get("timezone_abbreviation"),
        "utc_offset_seconds": payload.get("utc_offset_seconds"),
        "units": {
            **{
                output_field: DAILY_UNITS[api_field]
                for output_field, api_field in DAILY_FIELDS.items()
            },
            "relative_humidity_mean_pct": "%",
            "relative_humidity_hours_missing": "hours",
            "missing_variables": "semicolon-separated output column names",
        },
    }
    return rows, response_metadata


def _csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output, fieldnames=OUTPUT_FIELDS, extrasaction="raise", lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _atomic_write(path: Path, content: bytes) -> None:
    temporary_path: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
            temporary_file.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(temporary_file.fileno(), 0o644)
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, path)
    except OSError as exc:
        raise WeatherCollectionError(
            f"Impossible d'écrire le fichier {path}: {exc}."
        ) from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _missing_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    fields = (*DAILY_FIELDS, "relative_humidity_mean_pct")
    return {
        field: sum(row[field] is None for row in rows)
        for field in fields
        if any(row[field] is None for row in rows)
    }


def collect_weather(
    latitude: float,
    longitude: float,
    start_date: str,
    end_date: str,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    *,
    offline: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    sleeper: Callable[[float], None] | None = None,
) -> CollectionResult:
    """Télécharge ou réutilise le cache associé aux coordonnées et à la période."""
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise WeatherCollectionError("Le timeout doit être un nombre fini supérieur à zéro.")
    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or max_attempts < 1
    ):
        raise WeatherCollectionError("Le nombre de tentatives doit être supérieur à zéro.")

    parameters, start, end, checked_latitude, checked_longitude = _request_parameters(
        latitude, longitude, start_date, end_date
    )
    fingerprint = _request_fingerprint(parameters)
    raw_path, csv_path, metadata_path = _cache_paths(
        Path(output_dir), fingerprint
    )
    sleeper = sleeper or time.sleep

    if offline:
        try:
            raw_response = raw_path.read_bytes()
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise WeatherCollectionError(
                f"Cache absent pour ces paramètres : {raw_path.parent}."
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise WeatherCollectionError(
                f"Cache illisible dans {raw_path.parent}: {exc}."
            ) from exc
        if (
            not isinstance(metadata, dict)
            or metadata.get("request_fingerprint") != fingerprint
            or metadata.get("parameters") != parameters
        ):
            raise WeatherCollectionError(
                f"Les métadonnées du cache ne correspondent pas à cette requête : "
                f"{metadata_path}."
            )
        checksum = hashlib.sha256(raw_response).hexdigest()
        if metadata.get("sha256") != checksum:
            raise WeatherCollectionError(
                f"La réponse brute du cache ne correspond pas à son checksum : {raw_path}."
            )
    else:
        raw_response = _fetch_response(
            parameters, timeout, max_attempts, sleeper
        )
        metadata = {}

    payload = _response_object(raw_response)
    rows, response_metadata = _validate_response(payload, start, end)
    csv_content = _csv_bytes(rows)

    if not offline:
        metadata = {
            "source": "Open-Meteo Historical Weather API",
            "documentation": DOCUMENTATION_URL,
            "endpoint": ENDPOINT,
            "data_type": "gridded weather reanalysis, not parcel-level observations",
            "model": "ERA5",
            "spatial_resolution": "0.25° (approximately 25 km)",
            "temporal_resolution": "daily",
            "parameters": parameters,
            "requested_coordinates": {
                "latitude": checked_latitude,
                "longitude": checked_longitude,
            },
            **response_metadata,
            "requested_period": {
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            },
            "returned_period": {
                "start_date": rows[0]["date"],
                "end_date": rows[-1]["date"],
            },
            "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
            "sha256": hashlib.sha256(raw_response).hexdigest(),
            "request_fingerprint": fingerprint,
        }
        _atomic_write(raw_path, raw_response)
        _atomic_write(csv_path, csv_content)
        _atomic_write(
            metadata_path,
            (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    else:
        _atomic_write(csv_path, csv_content)

    return CollectionResult(
        raw_json_path=raw_path,
        csv_path=csv_path,
        metadata_path=metadata_path,
        row_count=len(rows),
        period_start=rows[0]["date"],
        period_end=rows[-1]["date"],
        missing_counts=_missing_counts(rows),
        offline=offline,
    )


def _latitude_argument(value: str) -> float:
    try:
        return _coordinate(float(value), "latitude", -90, 90)
    except (ValueError, WeatherCollectionError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _longitude_argument(value: str) -> float:
    try:
        return _coordinate(float(value), "longitude", -180, 180)
    except (ValueError, WeatherCollectionError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _date_argument(value: str) -> str:
    try:
        _iso_date(value, "La date")
    except WeatherCollectionError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--latitude",
        type=_latitude_argument,
        default=DEMO_LATITUDE,
        help=f"latitude WGS84 (défaut de démonstration : {DEMO_LATITUDE})",
    )
    parser.add_argument(
        "--longitude",
        type=_longitude_argument,
        default=DEMO_LONGITUDE,
        help=f"longitude WGS84 (défaut de démonstration : {DEMO_LONGITUDE})",
    )
    parser.add_argument("--start-date", required=True, type=_date_argument)
    parser.add_argument("--end-date", required=True, type=_date_argument)
    parser.add_argument(
        "--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR,
        help=f"répertoire local de cache (défaut : {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--offline", action="store_true",
        help="reconstruit le CSV depuis le JSON mis en cache sans accès réseau",
    )
    args = parser.parse_args(argv)

    try:
        result = collect_weather(
            args.latitude,
            args.longitude,
            args.start_date,
            args.end_date,
            args.output_dir,
            offline=args.offline,
        )
    except WeatherCollectionError as exc:
        print(f"Erreur météo : {exc}", file=sys.stderr)
        return 1

    print(f"JSON brut : {result.raw_json_path}")
    print(f"CSV : {result.csv_path}")
    print(f"Métadonnées : {result.metadata_path}")
    from irrigation_edge_ai.cache_quality import check_cache_freshness

    quality = check_cache_freshness(result.metadata_path)
    print(f"Qualité du cache : {quality}")

    if quality["status"] != "fresh":
        print(
            "AVERTISSEMENT : fraîcheur du téléchargement non garantie.",
            file=sys.stderr,
        )

    print(f"Lignes : {result.row_count}")
    print(f"Période obtenue : {result.period_start} à {result.period_end}")
    if result.missing_counts:
        missing = ", ".join(
            f"{field}: {count}" for field, count in result.missing_counts.items()
        )
        print(f"Valeurs manquantes : {missing}")
    else:
        print("Valeurs manquantes : aucune")
    if result.offline:
        print("Mode hors ligne : CSV reconstruit depuis le JSON en cache.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
