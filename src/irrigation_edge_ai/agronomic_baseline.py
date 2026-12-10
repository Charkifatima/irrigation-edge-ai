"""Generate a documented FAO-56-inspired tomato irrigation proxy."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date, timedelta
import json
import math
from pathlib import Path
import sys
from typing import Iterable, Mapping


@dataclass(frozen=True)
class CropCalendar:
    planting_month: int = 4
    planting_day: int = 1
    initial_days: int = 30
    development_days: int = 40
    midseason_days: int = 45
    late_days: int = 30
    kc_initial: float = 0.60
    kc_midseason: float = 1.15
    kc_end: float = 0.70

    @property
    def total_days(self) -> int:
        return (
            self.initial_days
            + self.development_days
            + self.midseason_days
            + self.late_days
        )


@dataclass(frozen=True)
class SoilProfile:
    field_capacity_m3_m3: float = 0.15
    wilting_point_m3_m3: float = 0.06
    root_depth_m: float = 0.8
    depletion_fraction: float = 0.40

    @property
    def total_available_water_mm(self) -> float:
        return (
            1000
            * (self.field_capacity_m3_m3 - self.wilting_point_m3_m3)
            * self.root_depth_m
        )

    @property
    def readily_available_water_mm(self) -> float:
        return self.depletion_fraction * self.total_available_water_mm


class BaselineInputError(Exception):
    """Invalid or incomplete weather input for the daily water balance."""


CALENDAR = CropCalendar()
SOIL = SoilProfile()
WEATHER_COLUMNS = ("date", "et0_fao_mm", "precipitation_sum_mm")
OUTPUT_COLUMNS = (
    "date",
    "crop_year",
    "crop",
    "growth_stage",
    "et0_mm_day",
    "kc",
    "etc_mm_day",
    "precipitation_mm_day",
    "effective_rain_mm_day",
    "dr_start_mm",
    "dr_without_irrigation_mm",
    "taw_mm",
    "raw_mm",
    "net_irrigation_proxy_mm_day",
    "net_irrigation_proxy_l_day",
    "surplus_rain_drainage_mm_day",
)


def crop_coefficient(day_index: int, calendar: CropCalendar = CALENDAR) -> float:
    """Return daily Kc from a linear four-stage crop-coefficient curve."""
    if not 0 <= day_index < calendar.total_days:
        raise ValueError("day_index is outside the crop calendar")

    if day_index < calendar.initial_days:
        return calendar.kc_initial

    development_end = calendar.initial_days + calendar.development_days
    if day_index < development_end:
        progress = (
            day_index - calendar.initial_days + 1
        ) / calendar.development_days
        return calendar.kc_initial + progress * (
            calendar.kc_midseason - calendar.kc_initial
        )

    midseason_end = development_end + calendar.midseason_days
    if day_index < midseason_end:
        return calendar.kc_midseason

    late_day = day_index - midseason_end + 1
    progress = late_day / calendar.late_days
    return calendar.kc_midseason + progress * (
        calendar.kc_end - calendar.kc_midseason
    )


def daily_water_balance(
    et0_mm_day: float,
    precipitation_mm_day: float,
    kc: float,
    depletion_start_mm: float,
    area_m2: float,
    soil: SoilProfile = SOIL,
) -> dict[str, float]:
    """Compute one daily proxy step, keeping water depths in millimetres."""
    etc = et0_mm_day * kc
    water_before_rain = depletion_start_mm + etc
    effective_rain = min(precipitation_mm_day, water_before_rain)
    depletion_without_irrigation = max(0.0, water_before_rain - effective_rain)
    irrigation = max(
        0.0, depletion_without_irrigation - soil.readily_available_water_mm
    )
    depletion_end = depletion_without_irrigation - irrigation

    return {
        "etc_mm_day": etc,
        "effective_rain_mm_day": effective_rain,
        "dr_without_irrigation_mm": depletion_without_irrigation,
        "net_irrigation_proxy_mm_day": irrigation,
        "net_irrigation_proxy_l_day": irrigation * area_m2,
        "surplus_rain_drainage_mm_day": precipitation_mm_day - effective_rain,
        "dr_end_mm": depletion_end,
    }


def _read_number(row: Mapping[str, str], field: str, line_number: int) -> float:
    value = row.get(field, "")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise BaselineInputError(
            f"Ligne {line_number}: valeur manquante ou invalide pour {field}."
        ) from exc
    if not math.isfinite(number) or number < 0:
        raise BaselineInputError(
            f"Ligne {line_number}: {field} doit être fini et positif ou nul."
        )
    return number


def read_weather(path: Path) -> list[dict[str, object]]:
    """Read the project's daily weather CSV format and validate its inputs."""
    try:
        source = path.open("r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise BaselineInputError(f"Impossible d'ouvrir {path}: {exc}") from exc

    with source:
        reader = csv.DictReader(source)
        missing_columns = [
            name for name in WEATHER_COLUMNS if name not in (reader.fieldnames or [])
        ]
        if missing_columns:
            raise BaselineInputError(
                "Colonnes météo manquantes: " + ", ".join(missing_columns)
            )

        rows: list[dict[str, object]] = []
        seen_dates: set[date] = set()
        for line_number, row in enumerate(reader, start=2):
            try:
                day = date.fromisoformat(row.get("date", ""))
            except ValueError as exc:
                raise BaselineInputError(
                    f"Ligne {line_number}: date invalide."
                ) from exc
            if day in seen_dates:
                raise BaselineInputError(f"Ligne {line_number}: date dupliquée {day}.")
            seen_dates.add(day)
            et0 = _read_number(row, "et0_fao_mm", line_number)
            precipitation = _read_number(row, "precipitation_sum_mm", line_number)
            rows.append(
                {
                    "date": day,
                    "et0_fao_mm": et0,
                    "precipitation_sum_mm": precipitation,
                }
            )
    return sorted(rows, key=lambda row: row["date"])


def _crop_day(day: date, calendar: CropCalendar) -> tuple[int, int] | None:
    planting_date = date(day.year, calendar.planting_month, calendar.planting_day)
    day_index = (day - planting_date).days
    if 0 <= day_index < calendar.total_days:
        return day.year, day_index
    return None


def generate_proxy(
    weather_rows: Iterable[Mapping[str, object]],
    area_m2: float = 10_000,
    calendar: CropCalendar = CALENDAR,
    soil: SoilProfile = SOIL,
    allow_incomplete_seasons: bool = False,
) -> list[dict[str, object]]:
    """Generate seasonal tomato proxy labels and daily water-balance fields."""
    if not math.isfinite(area_m2) or area_m2 <= 0:
        raise BaselineInputError("La surface doit être finie et strictement positive.")

    weather_by_date = {row["date"]: row for row in weather_rows}
    if not weather_by_date:
        raise BaselineInputError("Le fichier météo ne contient aucune ligne.")

    crop_years = {
        crop_day[0]
        for day in weather_by_date
        if (crop_day := _crop_day(day, calendar)) is not None
    }
    if not crop_years:
        raise BaselineInputError(
            "Aucune journée de la période culturale n'est présente."
        )

    output: list[dict[str, object]] = []
    for year in sorted(crop_years):
        planting_date = date(year, calendar.planting_month, calendar.planting_day)
        season_dates = [
            planting_date + timedelta(days=index)
            for index in range(calendar.total_days)
        ]
        if allow_incomplete_seasons:
            latest_available_date = max(
                day for day in weather_by_date if day.year == year
            )
            season_dates = [
                day for day in season_dates if day <= latest_available_date
            ]
        missing_dates = [
            day.isoformat() for day in season_dates if day not in weather_by_date
        ]
        if missing_dates and not allow_incomplete_seasons:
            raise BaselineInputError(
                f"Saison {year} incomplète; "
                f"première date manquante: {missing_dates[0]}."
            )
        if missing_dates:
            raise BaselineInputError(
                f"Saison {year} discontinue; "
                f"première date manquante: {missing_dates[0]}."
            )

        depletion = 0.0
        for day_index, day in enumerate(season_dates):
            weather = weather_by_date[day]
            et0 = float(weather["et0_fao_mm"])
            precipitation = float(weather["precipitation_sum_mm"])
            kc = crop_coefficient(day_index, calendar)
            balance = daily_water_balance(
                et0, precipitation, kc, depletion, area_m2, soil
            )
            depletion_start = depletion
            depletion = balance["dr_end_mm"]
            output.append(
                {
                    "date": day.isoformat(),
                    "crop_year": year,
                    "crop": "tomato",
                    "growth_stage": _growth_stage(day_index, calendar),
                    "et0_mm_day": et0,
                    "kc": kc,
                    "etc_mm_day": balance["etc_mm_day"],
                    "precipitation_mm_day": precipitation,
                    "effective_rain_mm_day": balance["effective_rain_mm_day"],
                    "dr_start_mm": depletion_start,
                    "dr_without_irrigation_mm": balance[
                        "dr_without_irrigation_mm"
                    ],
                    "taw_mm": soil.total_available_water_mm,
                    "raw_mm": soil.readily_available_water_mm,
                    "net_irrigation_proxy_mm_day": balance[
                        "net_irrigation_proxy_mm_day"
                    ],
                    "net_irrigation_proxy_l_day": balance[
                        "net_irrigation_proxy_l_day"
                    ],
                    "surplus_rain_drainage_mm_day": balance[
                        "surplus_rain_drainage_mm_day"
                    ],
                }
            )
    return output


def _growth_stage(day_index: int, calendar: CropCalendar) -> str:
    if day_index < calendar.initial_days:
        return "initial"
    if day_index < calendar.initial_days + calendar.development_days:
        return "development"
    if (
        day_index
        < calendar.initial_days + calendar.development_days + calendar.midseason_days
    ):
        return "midseason"
    return "late"


def persistence_metrics(
    proxy_rows: Iterable[Mapping[str, object]],
) -> dict[str, float | int]:
    """Score one-day persistence without carrying values across crop seasons."""
    grouped: dict[int, list[float]] = {}
    for row in proxy_rows:
        grouped.setdefault(int(row["crop_year"]), []).append(
            float(row["net_irrigation_proxy_mm_day"])
        )

    errors = [
        previous - actual
        for values in grouped.values()
        for previous, actual in zip(values, values[1:])
    ]
    if not errors:
        raise BaselineInputError(
            "La persistance nécessite au moins deux jours proxy dans une saison."
        )
    return {
        "evaluation_days": len(errors),
        "mae_mm_day": sum(abs(error) for error in errors) / len(errors),
        "rmse_mm_day": math.sqrt(sum(error * error for error in errors) / len(errors)),
    }


def _write_outputs(
    rows: list[dict[str, object]],
    output_path: Path,
    metrics_path: Path,
    area_m2: float,
) -> dict[str, object]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    key: (
                        f"{value:.6f}"
                        if isinstance(value, float)
                        else value
                    )
                    for key, value in row.items()
                }
            )

    metrics: dict[str, object] = {
        "target": "net_irrigation_proxy_mm_day",
        "target_status": "agronomic proxy; not measured field irrigation",
        "formula_reference": {
            "description": (
                "Deterministic water-balance generator; identity check only."
            ),
            "mae_mm_day": 0.0,
            "rmse_mm_day": 0.0,
        },
        "persistence_baseline": {
            "method": "today's proxy prediction = previous day's proxy",
            **persistence_metrics(rows),
        },
        "sample_count": len(rows),
        "crop_years": sorted({int(row["crop_year"]) for row in rows}),
        "area_m2": area_m2,
        "soil_taw_mm": SOIL.total_available_water_mm,
        "soil_raw_mm": SOIL.readily_available_water_mm,
        "evaluation_note": (
            "MAE/RMSE evaluate persistence against the generated proxy only; "
            "no field irrigation ground truth is available."
        ),
    }
    with metrics_path.open("w", encoding="utf-8") as metrics_file:
        json.dump(metrics, metrics_file, indent=2, ensure_ascii=False)
        metrics_file.write("\n")
    return metrics


def _positive_area(value: str) -> float:
    try:
        area = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("La surface doit être numérique.") from exc
    if not math.isfinite(area) or area <= 0:
        raise argparse.ArgumentTypeError(
            "La surface doit être finie et strictement positive."
        )
    return area


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path, required=True, help="CSV météo journalier"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/processed/tomato_irrigation_proxy.csv"),
    )
    parser.add_argument(
        "--metrics-output",
        type=Path,
        default=Path("data/processed/tomato_proxy_metrics.json"),
    )
    parser.add_argument(
        "--area-m2",
        type=_positive_area,
        default=10_000.0,
        help="surface en m² pour convertir les mm en litres",
    )
    args = parser.parse_args(argv)

    try:
        rows = generate_proxy(read_weather(args.input), area_m2=args.area_m2)
        metrics = _write_outputs(rows, args.output, args.metrics_output, args.area_m2)
    except (BaselineInputError, OSError) as exc:
        print(f"Erreur baseline agronomique : {exc}", file=sys.stderr)
        return 1

    persistence = metrics["persistence_baseline"]
    print(f"Proxy : {args.output} ({len(rows)} jours)")
    print(f"Métriques : {args.metrics_output}")
    print(
        "Persistance vs proxy : "
        f"MAE={persistence['mae_mm_day']:.4f} mm/jour, "
        f"RMSE={persistence['rmse_mm_day']:.4f} mm/jour"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
