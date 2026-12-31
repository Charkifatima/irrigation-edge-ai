import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

from irrigation_edge_ai import weather_collect
from irrigation_edge_ai.daily_dataops import (
    DEFAULT_STUDY_AREA_LATITUDE,
    DEFAULT_STUDY_AREA_LONGITUDE,
    DataOpsError,
    DataQualityError,
    build_daily_features,
    calculate_duration_seconds,
    clean_weather_rows,
    collect_weather_for_issue,
    load_weather_source,
    save_daily_features,
    validate_weather_rows,
    write_execution_report,
)


def api_response(issue_date: date, *, invalid_temperature: bool = False) -> bytes:
    start_date = issue_date - timedelta(days=7)
    dates = [start_date + timedelta(days=index) for index in range(8)]
    daily = {
        "temperature_2m_mean": [30.0 if invalid_temperature else 20.0] * 8,
        "temperature_2m_max": [25.0] * 8,
        "temperature_2m_min": [15.0] * 8,
        "precipitation_sum": [1.0] * 8,
        "wind_speed_10m_max": [12.0] * 8,
        "shortwave_radiation_sum": [15.0] * 8,
        "et0_fao_evapotranspiration": [3.0] * 8,
    }
    hourly_times = [
        f"{day.isoformat()}T{hour:02d}:00"
        for day in dates
        for hour in range(24)
    ]
    payload = {
        "latitude": 30.25,
        "longitude": -9.5,
        "elevation": 44.0,
        "timezone": "Africa/Casablanca",
        "timezone_abbreviation": "GMT",
        "utc_offset_seconds": 0,
        "daily": {
            "time": [day.isoformat() for day in dates],
            **daily,
        },
        "daily_units": {
            "time": "iso8601",
            "temperature_2m_mean": "°C",
            "temperature_2m_max": "°C",
            "temperature_2m_min": "°C",
            "precipitation_sum": "mm",
            "wind_speed_10m_max": "km/h",
            "shortwave_radiation_sum": "MJ/m²",
            "et0_fao_evapotranspiration": "mm",
        },
        "hourly": {
            "time": hourly_times,
            "relative_humidity_2m": [60.0] * len(hourly_times),
        },
        "hourly_units": {
            "time": "iso8601",
            "relative_humidity_2m": "%",
        },
    }
    return json.dumps(payload).encode("utf-8")


class DailyDataOpsTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.issue_date = date(2025, 11, 11)
        self.cache_dir = self.root / "cache"
        self.output_dir = self.root / "output"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def collect_online(self, *, invalid_temperature: bool = False):
        raw_response = api_response(
            self.issue_date,
            invalid_temperature=invalid_temperature,
        )
        with patch.object(
            weather_collect,
            "urlopen",
            return_value=io.BytesIO(raw_response),
        ):
            return collect_weather_for_issue(
                self.issue_date,
                self.cache_dir,
            )

    def test_end_to_end_offline_replay_and_date_partition_are_idempotent(self):
        online_source = self.collect_online()
        self.assertFalse(online_source["offline"])
        metadata = json.loads(
            Path(online_source["metadata_path"]).read_text(encoding="utf-8")
        )
        self.assertEqual(
            metadata["requested_coordinates"],
            {
                "latitude": DEFAULT_STUDY_AREA_LATITUDE,
                "longitude": DEFAULT_STUDY_AREA_LONGITUDE,
            },
        )
        self.assertEqual(
            metadata["returned_coordinates"],
            {
                "latitude": 30.25,
                "longitude": -9.5,
                "elevation_m": 44.0,
            },
        )
        for path in (*self.cache_dir.rglob("*.csv"), *self.cache_dir.rglob("*.json")):
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)

        source_rows, metadata = load_weather_source(
            online_source,
            self.issue_date,
        )
        valid_rows = validate_weather_rows(
            source_rows,
            metadata,
            self.issue_date,
        )
        cleaned_rows = clean_weather_rows(valid_rows)
        feature = build_daily_features(
            cleaned_rows,
            self.issue_date,
            metadata,
        )
        first_path = save_daily_features(feature, self.output_dir)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(first_path.stat().st_mode), 0o644)
        first_content = first_path.read_bytes()

        with patch.object(weather_collect, "urlopen") as open_url:
            replayed_source = collect_weather_for_issue(
                self.issue_date,
                self.cache_dir,
                offline=True,
            )
        open_url.assert_not_called()
        self.assertTrue(replayed_source["offline"])

        replay_rows, replay_metadata = load_weather_source(
            replayed_source,
            self.issue_date,
        )
        replay_features = build_daily_features(
            clean_weather_rows(
                validate_weather_rows(
                    replay_rows,
                    replay_metadata,
                    self.issue_date,
                )
            ),
            self.issue_date,
            replay_metadata,
        )
        second_path = save_daily_features(replay_features, self.output_dir)

        self.assertEqual(first_path, second_path)
        self.assertEqual(first_content, second_path.read_bytes())
        self.assertEqual(len(list((self.output_dir / "datasets").glob("*.csv"))), 1)
        with second_path.open(encoding="utf-8", newline="") as output_file:
            saved_rows = list(csv.DictReader(output_file))
        self.assertEqual(len(saved_rows), 1)
        self.assertEqual(saved_rows[0]["target_date"], "2025-11-12")
        self.assertEqual(saved_rows[0]["temperature_mean_c_7d_mean"], "20.0")

    def test_execution_report_json_is_readable_without_world_write_access(self):
        report_path = write_execution_report(
            {"status": "SUCCESS"},
            self.output_dir,
            self.issue_date,
            "manual__test",
        )

        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(report_path.stat().st_mode), 0o644)

    def test_duration_uses_execution_timestamps_not_the_logical_date(self):
        logical_date = datetime(2025, 11, 12, 6, tzinfo=timezone.utc)
        finished_at = datetime(2026, 12, 12, 12, 0, 8, 250000, tzinfo=timezone.utc)
        started_at = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)

        duration = calculate_duration_seconds(started_at.isoformat(), finished_at)

        self.assertEqual(duration, 8.25)
        self.assertGreater(
            (finished_at - logical_date).total_seconds(),
            365 * 24 * 60 * 60,
        )

    def test_missing_offline_source_fails_explicitly(self):
        with patch.object(weather_collect, "urlopen") as open_url:
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError,
                "Cache absent",
            ):
                collect_weather_for_issue(
                    self.issue_date,
                    self.cache_dir,
                    offline=True,
                )
        open_url.assert_not_called()

    def test_unavailable_online_source_fails_without_fallback(self):
        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=URLError("source unavailable"),
            ) as open_url,
            patch.object(weather_collect.time, "sleep"),
        ):
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError,
                "Échec réseau après 3 tentatives",
            ):
                collect_weather_for_issue(
                    self.issue_date,
                    self.cache_dir,
                )
        self.assertEqual(open_url.call_count, 3)

    def test_cleaning_projects_only_validated_feature_inputs(self):
        source = self.collect_online()
        rows, metadata = load_weather_source(source, self.issue_date)
        validated = validate_weather_rows(rows, metadata, self.issue_date)

        cleaned = clean_weather_rows(validated)

        self.assertEqual(len(cleaned), 8)
        self.assertEqual(
            set(cleaned[0]),
            {
                "date",
                "temperature_mean_c",
                "precipitation_sum_mm",
                "relative_humidity_mean_pct",
                "et0_fao_mm",
            },
        )

    def test_invalid_temperature_is_rejected_by_existing_quality_rules(self):
        source = self.collect_online(invalid_temperature=True)
        rows, metadata = load_weather_source(source, self.issue_date)

        with self.assertRaises(DataQualityError) as caught:
            validate_weather_rows(rows, metadata, self.issue_date)

        self.assertEqual(caught.exception.rejected_rows, 8)
        self.assertIn("Températures incohérentes", str(caught.exception))

    def test_features_reject_any_weather_after_issue_date(self):
        source = self.collect_online()
        rows, metadata = load_weather_source(source, self.issue_date)
        cleaned_rows = clean_weather_rows(
            validate_weather_rows(rows, metadata, self.issue_date)
        )
        future_row = dict(cleaned_rows[-1])
        future_row["date"] = (self.issue_date + timedelta(days=1)).isoformat()

        with self.assertRaisesRegex(DataOpsError, "date future"):
            build_daily_features(
                [*cleaned_rows, future_row],
                self.issue_date,
                metadata,
            )


if __name__ == "__main__":
    unittest.main()
