"""Tests complémentaires de résilience TMGROUP-29."""

import io
import json
import tempfile
import unittest

from pathlib import Path
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from irrigation_edge_ai import weather_collect
from test_weather_collect import api_response


class WeatherResilienceTest(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.args = {
            "latitude": 33.5731,
            "longitude": -7.5898,
            "start_date": "2024-06-01",
            "end_date": "2024-06-02",
            "output_dir": Path(self.temp_dir.name),
        }

    def collect(self, **overrides):
        return weather_collect.collect_weather(
            **(self.args | overrides)
        )

    def http_error(self, status):
        return HTTPError(
            weather_collect.ENDPOINT,
            status,
            "Simulated HTTP error",
            Message(),
            None,
        )

    def create_cache(self):
        with patch.object(
            weather_collect,
            "urlopen",
            return_value=io.BytesIO(api_response()),
        ):
            return self.collect()

    def test_http_503_then_recovery(self):
        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=[
                    self.http_error(503),
                    io.BytesIO(api_response()),
                ],
            ) as request,
            patch.object(weather_collect.time, "sleep") as sleep,
        ):
            result = self.collect()

        self.assertEqual(result.row_count, 2)
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_persistent_http_500(self):
        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=self.http_error(500),
            ) as request,
            patch.object(weather_collect.time, "sleep"),
        ):
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError,
                "HTTP 500 après 3 tentatives",
            ):
                self.collect()

        self.assertEqual(request.call_count, 3)

    def test_persistent_http_429(self):
        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=self.http_error(429),
            ) as request,
            patch.object(weather_collect.time, "sleep"),
        ):
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError,
                "HTTP 429 après 3 tentatives",
            ):
                self.collect()

        self.assertEqual(request.call_count, 3)

    def test_network_failure_then_recovery(self):
        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=[
                    URLError("Network unavailable"),
                    io.BytesIO(api_response()),
                ],
            ) as request,
            patch.object(weather_collect.time, "sleep"),
        ):
            result = self.collect()

        self.assertEqual(result.row_count, 2)
        self.assertEqual(request.call_count, 2)

    def test_network_failure_then_offline_cache(self):
        cached = self.create_cache()

        with (
            patch.object(
                weather_collect,
                "urlopen",
                side_effect=URLError("Network unavailable"),
            ) as request,
            patch.object(weather_collect.time, "sleep"),
        ):
            with self.assertRaises(
                weather_collect.WeatherCollectionError
            ):
                self.collect()

        self.assertEqual(request.call_count, 3)

        with patch.object(weather_collect, "urlopen") as request:
            result = self.collect(offline=True)

        request.assert_not_called()
        self.assertTrue(result.offline)
        self.assertEqual(result.row_count, cached.row_count)

    def test_missing_cache(self):
        with patch.object(weather_collect, "urlopen") as request:
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError,
                "Cache absent",
            ):
                self.collect(offline=True)

        request.assert_not_called()

    def test_corrupted_cache(self):
        result = self.create_cache()
        result.raw_json_path.write_bytes(b"corrupted")

        with self.assertRaisesRegex(
            weather_collect.WeatherCollectionError,
            "checksum",
        ):
            self.collect(offline=True)

    def test_cache_metadata_mismatch(self):
        result = self.create_cache()

        metadata = json.loads(
            result.metadata_path.read_text(encoding="utf-8")
        )

        metadata["request_fingerprint"] = "invalid"

        result.metadata_path.write_text(
            json.dumps(metadata),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(
            weather_collect.WeatherCollectionError,
            "métadonnées",
        ):
            self.collect(offline=True)

    def test_incomplete_daily_period(self):
        raw = api_response(days=1)

        with patch.object(
            weather_collect,
            "urlopen",
            return_value=io.BytesIO(raw),
        ):
            with self.assertRaisesRegex(
                weather_collect.WeatherCollectionError,
                "incomplète",
            ):
                self.collect()

    def test_old_historical_cache_behavior(self):
        result = self.create_cache()

        metadata = json.loads(
            result.metadata_path.read_text(encoding="utf-8")
        )

        metadata["downloaded_at_utc"] = "2020-01-01T00:00:00+00:00"

        result.metadata_path.write_text(
            json.dumps(metadata),
            encoding="utf-8",
        )

        with patch.object(weather_collect, "urlopen") as request:
            offline = self.collect(offline=True)

        request.assert_not_called()
        self.assertTrue(offline.offline)
        self.assertEqual(offline.row_count, 2)


if __name__ == "__main__":
    unittest.main()
