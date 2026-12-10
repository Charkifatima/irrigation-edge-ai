"""Build daily weather features for a forecast issued on J and targeting J+1."""

import argparse
import csv
import math
from calendar import isleap
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from pathlib import Path

WEATHER_COLUMNS = (
    "temperature_mean_c",
    "precipitation_sum_mm",
    "relative_humidity_mean_pct",
    "et0_fao_mm",
)
LAGS = (0, 1, 3, 7)
WINDOW_COLUMNS = (
    "temperature_mean_c_7d_mean",
    "precipitation_sum_mm_7d_sum",
    "relative_humidity_mean_pct_7d_mean",
    "et0_fao_mm_7d_mean",
)
FEATURE_COLUMNS = (
    *(f"{column}_lag_{lag}d" for column in WEATHER_COLUMNS for lag in LAGS),
    *WINDOW_COLUMNS,
    "day_of_year_sin",
    "day_of_year_cos",
    "month",
    "season",
)
OUTPUT_COLUMNS = (
    "issue_date", "target_date", "horizon_days", "weather_cutoff_date",
    "weather_source", *FEATURE_COLUMNS,
)
WeatherDay = tuple[float | None, ...]
FeatureRow = dict[str, date | int | float | str | None]


def _weather_number(value: str | float | None) -> float | None:
    if value is None or value == "":
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def build_weather_features(
    weather_rows: Iterable[Mapping[str, str | float | None]],
    issue_dates: Iterable[date],
    *,
    weather_source: str,
    availability_delay_days: int,
) -> Iterable[FeatureRow]:
    """Yield features for explicit issue dates using a caller-verified daily cutoff.

    A delay of zero assumes complete J aggregates are available by issuance.
    Missing dates and values yield None. Windows require seven valid days.
    """
    if type(availability_delay_days) is not int or availability_delay_days < 0:
        raise ValueError("availability_delay_days must be a nonnegative integer")
    if not weather_source.strip():
        raise ValueError("weather_source must identify the input data")

    weather: dict[date, WeatherDay] = {}
    for row in weather_rows:
        day = date.fromisoformat(str(row["date"]))
        if day in weather:
            raise ValueError(f"Duplicate weather date: {day}")
        weather[day] = tuple(_weather_number(row[column]) for column in WEATHER_COLUMNS)

    missing_day = (None,) * len(WEATHER_COLUMNS)
    for issue_date in issue_dates:
        cutoff = issue_date - timedelta(days=availability_delay_days)
        historical_days = [
            weather.get(day, missing_day) if day <= cutoff else missing_day
            for day in (issue_date - timedelta(days=lag) for lag in range(8))
        ]
        target_date = issue_date + timedelta(days=1)
        phase = math.tau * (target_date.timetuple().tm_yday - 1) / (
            366 if isleap(target_date.year) else 365
        )
        features: FeatureRow = {
            "issue_date": issue_date,
            "target_date": target_date,
            "horizon_days": 1,
            "weather_cutoff_date": cutoff,
            "weather_source": weather_source,
        }
        for index, column in enumerate(WEATHER_COLUMNS):
            for lag in LAGS:
                features[f"{column}_lag_{lag}d"] = historical_days[lag][index]
            values = [day[index] for day in historical_days[:7] if day[index] is not None]
            window_value = None
            if len(values) == 7:
                total = sum(values)
                window_value = total if column == "precipitation_sum_mm" else total / 7
            features[WINDOW_COLUMNS[index]] = window_value
        features.update(
            day_of_year_sin=math.sin(phase),
            day_of_year_cos=math.cos(phase),
            month=target_date.month,
            season=("hiver", "printemps", "été", "automne")[(target_date.month % 12) // 3],
        )
        yield features


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("weather_csv", type=Path)
    parser.add_argument("output_csv", type=Path)
    parser.add_argument("--weather-source", required=True)
    parser.add_argument("--availability-delay-days", type=int, required=True)
    args = parser.parse_args()
    with args.weather_csv.open(newline="", encoding="utf-8-sig") as source:
        weather_rows = list(csv.DictReader(source))
    issue_dates = sorted(date.fromisoformat(row["date"]) for row in weather_rows)
    features = list(build_weather_features(
        weather_rows,
        issue_dates,
        weather_source=args.weather_source,
        availability_delay_days=args.availability_delay_days,
    ))
    with args.output_csv.open("x", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        writer.writerows(features)


if __name__ == "__main__":
    main()
