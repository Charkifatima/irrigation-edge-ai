"""Tests ciblés du collecteur météo avec une API simulée."""

import csv
from datetime import date, timedelta
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from irrigation_edge_ai import weather_collect


def api_response(
    start: date = date(2024, 6, 1),
    days: int = 2,
    *,
    missing_daily: bool = False,
    missing_humidity: bool = False,
) -> bytes:
    dates = [start + timedelta(days=index) for index in range(days)]
    daily_fields = {
        "temperature_2m_mean": [20.0 + index for index in range(days)],
        "temperature_2m_max": [25.0 + index for index in range(days)],
        "temperature_2m_min": [15.0 + index for index in range(days)],
        "precipitation_sum": [0.0 for _ in dates],
        "wind_speed_10m_max": [12.0 for _ in dates],
        "shortwave_radiation_sum": [20.0 for _ in dates],
        "et0_fao_evapotranspiration": [3.0 for _ in dates],
    }
    if missing_daily:
        daily_fields["precipitation_sum"][0] = None
    hourly_times = [
        f"{day.isoformat()}T{hour:02d}:00"
        for day in dates
        for hour in range(24)
    ]
    humidity = [60.0 for _ in hourly_times]
    if missing_humidity:
        humidity[0] = None
    payload = {
        "latitude": 33.6,
        "longitude": -7.6,
        "elevation": 100.0,
        "timezone": "Africa/Casablanca",
        "timezone_abbreviation": "GMT",
        "utc_offset_seconds": 0,
        "daily": {
            "time": [day.isoformat() for day in dates],
            **daily_fields,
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
            "relative_humidity_2m": humidity,
        },
        "hourly_units": {
            "time": "iso8601",
            "relative_humidity_2m": "%",
        },
    }
    return json.dumps(payload).encode("utf-8")


class WeatherCollectTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.output_dir = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def collect(self, **overrides):
        args = {
            "latitude": 33.5731,
            "longitude": -7.5898,
            "start_date": "2024-06-01",
            "end_date": "2024-06-02",
            "output_dir": self.output_dir,
        }
        args.update(overrides)
        return weather_collect.collect_weather(**args)

    def http_response(self, raw):
        return io.BytesIO(raw)

    def test_valid_response_exports_csv_json_and_metadata(self):
        raw = api_response()
        with patch.object(
            weather_collect, "urlopen", return_value=self.http_response(raw)
        ) as open_url:
            result = self.collect()

        self.assertEqual(open_url.call_count, 1)
        self.assertEqual(result.row_count, 2)
        self.assertEqual((result.period_start, result.period_end), ("2024-06-01", "2024-06-02"))
        self.assertEqual(result.raw_json_path.read_bytes(), raw)
        for path in (result.raw_json_path, result.csv_path, result.metadata_path):
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        with result.csv_path.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["relative_humidity_mean_pct"], "60.0")
        self.assertEqual(rows[0]["shortwave_radiation_sum_mj_m2"], "20.0")
        self.assertEqual(rows[0]["missing_variables"], "")
        metadata = json.loads(result.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(metadata["model"], "ERA5")
        self.assertEqual(metadata["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(metadata["requested_coordinates"]["latitude"], 33.5731)
        self.assertEqual(metadata["returned_coordinates"]["latitude"], 33.6)

    def test_missing_values_are_preserved_and_flagged(self):
        with patch.object(
            weather_collect,
            "urlopen",
            return_value=self.http_response(
                api_response(missing_daily=True, missing_humidity=True)
            ),
        ):
            result = self.collect()

        with result.csv_path.open(encoding="utf-8", newline="") as file:
            row = next(csv.DictReader(file))
        self.assertEqual(row["precipitation_sum_mm"], "")
        self.assertEqual(row["relative_humidity_hours_missing"], "1")
        self.assertEqual(
            row["missing_variables"],
            "precipitation_sum_mm;relative_humidity_mean_pct_partial",
        )
        self.assertEqual(result.missing_counts["precipitation_sum_mm"], 1)

    def test_invalid_coordinates_and_dates_are_rejected_before_network(self):
        invalid_requests = (
            {"latitude": 91},
            {"longitude": float("nan")},
            {"start_date": "2024-02-30"},
            {"start_date": "2024-06-03", "end_date": "2024-06-02"},
            {
                "start_date": date.today().isoformat(),
                "end_date": (date.today() + timedelta(days=1)).isoformat(),
            },
        )
        for overrides in invalid_requests:
            with self.subTest(overrides=overrides):
                with patch.object(weather_collect, "urlopen") as open_url:
                    with self.assertRaises(weather_collect.WeatherCollectionError):
                        self.collect(**overrides)
                open_url.assert_not_called()

    def test_invalid_retry_and_timeout_parameters_are_rejected(self):
        for overrides in (
            {"timeout": 0},
            {"timeout": float("inf")},
            {"timeout": True},
            {"max_attempts": 0},
            {"max_attempts": 1.5},
            {"max_attempts": True},
        ):
            with self.subTest(overrides=overrides):
                with patch.object(weather_collect, "urlopen") as open_url:
                    with self.assertRaises(weather_collect.WeatherCollectionError):
                        self.collect(**overrides)
                open_url.assert_not_called()

    def test_malformed_payload_is_rejected(self):
        with patch.object(
            weather_collect,
            "urlopen",
            return_value=self.http_response(b'{"daily": []}'),
        ):
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError, "incomplète"
            ):
                self.collect()

    def test_timeout_retries_are_limited(self):
        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=URLError(TimeoutError("timed out")),
            ) as open_url,
            patch.object(weather_collect.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError, "3 tentatives"
            ):
                self.collect()
        self.assertEqual(open_url.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_http_429_honors_retry_after(self):
        headers = Message()
        headers["Retry-After"] = "7"
        too_many_requests = HTTPError(
            "https://archive-api.open-meteo.com", 429, "Too Many Requests", headers, None
        )
        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=[too_many_requests, self.http_response(api_response())],
            ),
            patch.object(weather_collect.time, "sleep") as sleep,
        ):
            result = self.collect()
        self.assertEqual(result.row_count, 2)
        sleep.assert_called_once_with(7.0)

    def test_definitive_http_error_is_not_retried(self):
        error = HTTPError(
            "https://archive-api.open-meteo.com", 400, "Bad Request", Message(), None
        )
        with patch.object(weather_collect, "urlopen", side_effect=error) as open_url:
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError, "HTTP 400"
            ):
                self.collect()
        open_url.assert_called_once()

    def test_cache_identity_changes_with_request_parameters(self):
        with patch.object(
            weather_collect,
            "urlopen",
            side_effect=[
                self.http_response(api_response()),
                self.http_response(api_response()),
            ],
        ):
            first = self.collect()
            other_coordinates = self.collect(latitude=34.0)
        self.assertNotEqual(first.raw_json_path.parent, other_coordinates.raw_json_path.parent)
        self.assertTrue(first.raw_json_path.exists())
        self.assertTrue(other_coordinates.raw_json_path.exists())

    def test_offline_rebuilds_csv_without_network(self):
        with patch.object(
            weather_collect,
            "urlopen",
            return_value=self.http_response(api_response()),
        ):
            online = self.collect()
        original_csv = online.csv_path.read_bytes()
        online.csv_path.write_bytes(b"partial or stale CSV\n")
        with patch.object(weather_collect, "urlopen") as open_url:
            offline = self.collect(offline=True)
        open_url.assert_not_called()
        self.assertTrue(offline.offline)
        self.assertEqual(offline.csv_path.read_bytes(), original_csv)
        self.assertEqual(offline.raw_json_path.read_bytes(), api_response())


if __name__ == "__main__":
    unittest.main()
