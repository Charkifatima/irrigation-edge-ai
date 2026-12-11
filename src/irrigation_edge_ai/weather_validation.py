"""Validation et transformation des données météo."""

import math
import hashlib
import json
import re

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class WeatherValidationError(ValueError):
    """Événement météorologique invalide."""


EXPECTED_UNITS = {
    "temperature_mean_c": "°C",
    "temperature_max_c": "°C",
    "temperature_min_c": "°C",
    "precipitation_sum_mm": "mm",
    "wind_speed_max_kmh": "km/h",
    "shortwave_radiation_sum_mj_m2": "MJ/m²",
    "et0_fao_mm": "mm",
    "relative_humidity_mean_pct": "%",
    "relative_humidity_hours_missing": "hours",
}


def validate_measurements(measurements, units):
    """Vérifier les variables météorologiques."""

    if not isinstance(measurements, dict):
        raise WeatherValidationError("Mesures invalides")

    if not isinstance(units, dict):
        raise WeatherValidationError("Unités invalides")

    cleaned = {}

    for field, expected_unit in EXPECTED_UNITS.items():

        if units.get(field) != expected_unit:
            raise WeatherValidationError(
                f"Unité incorrecte : {field}"
            )

        value = measurements.get(field)

        if value is None:
            raise WeatherValidationError(
                f"Valeur manquante : {field}"
            )

        if isinstance(value, bool) or not isinstance(
            value, (int, float)
        ):
            raise WeatherValidationError(
                f"Valeur non numérique : {field}"
            )

        if not math.isfinite(value):
            raise WeatherValidationError(
                f"Valeur non finie : {field}"
            )

        cleaned[field] = float(value)

    humidity = cleaned["relative_humidity_mean_pct"]

    if not 0 <= humidity <= 100:
        raise WeatherValidationError(
            "Humidité hors intervalle [0, 100]"
        )

    non_negative_fields = [
        "precipitation_sum_mm",
        "wind_speed_max_kmh",
        "shortwave_radiation_sum_mj_m2",
        "et0_fao_mm",
    ]

    for field in non_negative_fields:
        if cleaned[field] < 0:
            raise WeatherValidationError(
                f"Valeur négative : {field}"
            )

    if not (
        cleaned["temperature_min_c"]
        <= cleaned["temperature_mean_c"]
        <= cleaned["temperature_max_c"]
    ):
        raise WeatherValidationError(
            "Températures incohérentes"
        )

    missing_hours = cleaned[
        "relative_humidity_hours_missing"
    ]

    if not 0 <= missing_hours <= 24:
        raise WeatherValidationError(
            "Nombre d'heures manquantes invalide"
        )

    if not missing_hours.is_integer():
        raise WeatherValidationError(
            "Nombre d'heures manquantes non entier"
        )

    return cleaned


def calculate_climatic_deficit(measurements):
    """Calculer le déficit climatique simplifié."""

    et0 = measurements["et0_fao_mm"]
    precipitation = measurements["precipitation_sum_mm"]

    return round(max(0.0, et0 - precipitation), 3)
def validate_event(event):
    """Valider et transformer un événement Kafka complet."""

    if not isinstance(event, dict):
        raise WeatherValidationError("Événement invalide")

    version = event.get("schema_version")

    if type(version) is not int or version != 1:
        raise WeatherValidationError("Version du schéma invalide")

    if event.get("event_type") != "weather_daily":
        raise WeatherValidationError("Type d'événement invalide")

    event_id = event.get("event_id")

    if not isinstance(event_id, str) or not re.fullmatch(
        r"[a-f0-9]{64}", event_id
    ):
        raise WeatherValidationError("Identifiant invalide")

    if event.get("source") != "Open-Meteo Historical Weather API":
        raise WeatherValidationError("Source inconnue")

    if event.get("model") != "ERA5":
        raise WeatherValidationError("Modèle inconnu")

    if event.get("collection_mode") != "cache_replay":
        raise WeatherValidationError("Mode de collecte invalide")

    if event.get("data_type") != (
        "gridded weather reanalysis, not parcel-level observations"
    ):
        raise WeatherValidationError("Type de données invalide")

    try:
        observation_date = date.fromisoformat(
            event["observation_date"]
        )

        ingested_at = datetime.fromisoformat(
            event["ingested_at_utc"]
        )

    except (KeyError, ValueError, TypeError):
        raise WeatherValidationError("Date invalide") from None

    if ingested_at.utcoffset() != timedelta(0):
        raise WeatherValidationError("Horodatage non UTC")

    timezone_name = event.get("timezone")

    if not isinstance(timezone_name, str) or len(timezone_name) > 100:
        raise WeatherValidationError("Fuseau horaire invalide")

    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise WeatherValidationError("Fuseau horaire inconnu") from None

    coordinates = event.get("coordinates")

    if not isinstance(coordinates, dict):
        raise WeatherValidationError("Coordonnées invalides")

    latitude = coordinates.get("latitude")
    longitude = coordinates.get("longitude")

    for value, limit in [(latitude, 90), (longitude, 180)]:

        if isinstance(value, bool) or not isinstance(
            value, (int, float)
        ):
            raise WeatherValidationError("Coordonnée non numérique")

        if not -limit <= value <= limit:
            raise WeatherValidationError("Coordonnée hors limites")

    identity = {
        "source": event["source"],
        "model": event["model"],
        "coordinates": coordinates,
        "timezone": timezone_name,
        "observation_date": event["observation_date"],
    }

    expected_id = hashlib.sha256(
        json.dumps(identity, sort_keys=True).encode("utf-8")
    ).hexdigest()

    if event_id != expected_id:
        raise WeatherValidationError("Identifiant incohérent")

    missing_variables = event.get("missing_variables")

    if not isinstance(missing_variables, list):
        raise WeatherValidationError("Liste des valeurs manquantes invalide")

    if missing_variables:
        raise WeatherValidationError("Données météo incomplètes")

    cleaned = validate_measurements(
        event.get("measurements"),
        event.get("units"),
    )

    if cleaned["relative_humidity_hours_missing"] != 0:
        raise WeatherValidationError("Humidité journalière incomplète")

    return {
        "event_id": event_id,
        "observation_date": observation_date,
        "ingested_at_utc": ingested_at,
        "source": event["source"],
        "model": event["model"],
        "latitude": float(latitude),
        "longitude": float(longitude),
        "timezone": timezone_name,
        "collection_mode": event["collection_mode"],
        "data_type": event["data_type"],
        "measurements": cleaned,
        "units": EXPECTED_UNITS.copy(),
        "missing_variables": missing_variables,
        "climatic_deficit_mm": calculate_climatic_deficit(cleaned),
    }
