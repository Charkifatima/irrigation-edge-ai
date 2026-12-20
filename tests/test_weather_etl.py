"""Tests du pipeline météo TMGROUP-39."""

import copy
import json
import unittest

from types import SimpleNamespace
from unittest.mock import Mock, patch

from irrigation_edge_ai.weather_producer import create_event

from irrigation_edge_ai.weather_validation import (
    EXPECTED_UNITS,
    WeatherValidationError,
    validate_event,
    calculate_climatic_deficit,
)

from irrigation_edge_ai.weather_consumer import main, process_message


class WeatherETLTest(unittest.TestCase):

    def setUp(self):

        self.metadata = {
            "source": "Open-Meteo Historical Weather API",
            "model": "ERA5",
            "requested_coordinates": {
                "latitude": 30.3342,
                "longitude": -9.4972,
            },
            "timezone": "Africa/Casablanca",
            "data_type": (
                "gridded weather reanalysis, not parcel-level observations"
            ),
            "units": EXPECTED_UNITS.copy(),
        }

        self.row = {
            "date": "2024-06-01",
            "temperature_mean_c": "25",
            "temperature_max_c": "30",
            "temperature_min_c": "20",
            "precipitation_sum_mm": "1",
            "wind_speed_max_kmh": "15",
            "shortwave_radiation_sum_mj_m2": "25",
            "et0_fao_mm": "5",
            "relative_humidity_mean_pct": "60",
            "relative_humidity_hours_missing": "0",
            "missing_variables": "",
        }

        self.event = create_event(
            self.row,
            self.metadata,
        )

    def test_valid_event(self):
        result = validate_event(self.event)
        self.assertEqual(
            result["climatic_deficit_mm"], 4.0
        )

    def test_stable_event_id(self):
        second = create_event(
            self.row,
            self.metadata,
        )
        self.assertEqual(
            self.event["event_id"],
            second["event_id"],
        )

    def test_different_coordinates(self):
        metadata = copy.deepcopy(self.metadata)
        metadata["requested_coordinates"]["latitude"] = 33.5731

        second = create_event(self.row, metadata)

        self.assertNotEqual(
            self.event["event_id"],
            second["event_id"],
        )

    def test_missing_value(self):
        self.event["measurements"]["et0_fao_mm"] = None

        with self.assertRaises(WeatherValidationError):
            validate_event(self.event)

    def test_invalid_humidity(self):
        self.event["measurements"][
            "relative_humidity_mean_pct"
        ] = 150

        with self.assertRaises(WeatherValidationError):
            validate_event(self.event)

    def test_negative_precipitation(self):
        self.event["measurements"][
            "precipitation_sum_mm"
        ] = -5

        with self.assertRaises(WeatherValidationError):
            validate_event(self.event)

    def test_invalid_unit(self):
        self.event["units"]["et0_fao_mm"] = "kg"

        with self.assertRaises(WeatherValidationError):
            validate_event(self.event)

    def test_invalid_event_id(self):
        self.event["event_id"] = "invalid"

        with self.assertRaises(WeatherValidationError):
            validate_event(self.event)

    def test_incomplete_humidity(self):
        self.event["measurements"][
            "relative_humidity_hours_missing"
        ] = 3

        with self.assertRaises(WeatherValidationError):
            validate_event(self.event)

    def test_non_negative_deficit(self):
        result = calculate_climatic_deficit({
            "et0_fao_mm": 2,
            "precipitation_sum_mm": 5,
        })

        self.assertEqual(result, 0.0)

    def make_message(self, event):
        return SimpleNamespace(
            topic="raw_data",
            partition=0,
            offset=0,
            value=json.dumps(event).encode("utf-8"),
        )

    @patch(
        "irrigation_edge_ai.weather_consumer.persist_event"
    )
    def test_database_failure_does_not_commit(self, persist):

        persist.side_effect = RuntimeError(
            "Database unavailable"
        )

        consumer = Mock()
        producer = Mock()

        with self.assertRaises(RuntimeError):
            process_message(
                Mock(),
                producer,
                consumer,
                self.make_message(self.event),
            )

        consumer.commit.assert_not_called()
        producer.send.assert_not_called()

    @patch(
        "irrigation_edge_ai.weather_consumer.persist_event"
    )
    def test_invalid_event_routes_to_anomalies(self, persist):

        consumer = Mock()
        producer = Mock()

        process_message(
            Mock(),
            producer,
            consumer,
            self.make_message({"event_id": "invalid"}),
        )

        persist.assert_not_called()

        self.assertEqual(
            producer.send.call_args.args[0],
            "anomalies",
        )

        consumer.commit.assert_called_once()

    @patch(
        "irrigation_edge_ai.weather_consumer.persist_event"
    )
    def test_publication_failure_does_not_commit(self, persist):

        persist.return_value = True

        consumer = Mock()
        producer = Mock()

        producer.send.return_value.get.side_effect = (
            RuntimeError("Kafka unavailable")
        )

        with self.assertRaises(RuntimeError):
            process_message(
                Mock(),
                producer,
                consumer,
                self.make_message(self.event),
            )

        consumer.commit.assert_not_called()

    @patch("irrigation_edge_ai.weather_consumer.get_database_url")
    @patch("irrigation_edge_ai.weather_consumer.create_engine")
    @patch("irrigation_edge_ai.weather_consumer.KafkaProducer")
    @patch("irrigation_edge_ai.weather_consumer.KafkaConsumer")
    def test_consumer_group_and_offset_reset_are_configurable(
        self, kafka_consumer, _producer, engine, database_url
    ):
        class EmptyConsumer:
            def __iter__(self):
                return iter(())

            def close(self):
                pass

        kafka_consumer.return_value = EmptyConsumer()
        database_url.return_value = "postgresql://test"

        with patch(
            "sys.argv",
            [
                "weather_consumer",
                "--max-messages",
                "1",
                "--group-id",
                "tmg26-demo",
                "--auto-offset-reset",
                "latest",
            ],
        ):
            main()

        self.assertEqual(kafka_consumer.call_args.kwargs["group_id"], "tmg26-demo")
        self.assertEqual(
            kafka_consumer.call_args.kwargs["auto_offset_reset"], "latest"
        )
        engine.return_value.dispose.assert_called_once()


if __name__ == "__main__":
    unittest.main()
