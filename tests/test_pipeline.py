import argparse
import json
import unittest
from types import SimpleNamespace

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from irrigation_edge_ai.config import get_database_url
from irrigation_edge_ai.consumer import (
    MessageValidationError,
    UnknownSensorError,
    consume_messages,
    decode_message,
    process_message,
)
from irrigation_edge_ai.models import Base, Measurement, Parcel, Sensor
from irrigation_edge_ai.producer import non_negative_interval, positive_count


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(self.engine)

        with self.session_factory.begin() as session:
            parcel = Parcel(name="test-parcel")
            session.add(parcel)
            session.flush()
            session.add(Sensor(device_id="edge-sim-01", parcel_id=parcel.id))

    def tearDown(self):
        self.engine.dispose()

    def message(self, **overrides):
        data = {
            "schema_version": 1,
            "device_id": "edge-sim-01",
            "simulated": True,
            "sequence": 1,
            "timestamp_utc": "2026-12-07T12:00:00+00:00",
            "soil_moisture_pct": 40.0,
            "air_temperature_c": 25.0,
            "relative_humidity_pct": 55.0,
        }
        data.update(overrides)
        return data

    def measurement_count(self):
        with self.session_factory() as session:
            return session.scalar(select(func.count()).select_from(Measurement))

    def test_insert_and_replay_are_idempotent(self):
        message = self.message()

        self.assertTrue(process_message(message, self.session_factory))
        self.assertFalse(process_message(message, self.session_factory))
        self.assertEqual(self.measurement_count(), 1)

    def test_restarted_sequence_with_new_timestamp_is_not_discarded(self):
        first = self.message()
        second = self.message(
            timestamp_utc="2026-12-07T12:00:01+00:00",
        )

        self.assertTrue(process_message(first, self.session_factory))
        self.assertTrue(process_message(second, self.session_factory))
        self.assertEqual(self.measurement_count(), 2)

    def test_invalid_messages_are_rejected_before_persistence(self):
        invalid_messages = (
            self.message(sequence=True),
            self.message(timestamp_utc="2026-12-07T12:00:00"),
            self.message(soil_moisture_pct=101),
            self.message(relative_humidity_pct=float("nan")),
            self.message(schema_version=2),
        )
        for message in invalid_messages:
            with self.subTest(message=message):
                with self.assertRaises(MessageValidationError):
                    process_message(message, self.session_factory)
        self.assertEqual(self.measurement_count(), 0)

    def test_unknown_sensor_is_rejected(self):
        with self.assertRaises(UnknownSensorError):
            process_message(
                self.message(device_id="unknown"),
                self.session_factory,
            )
        self.assertEqual(self.measurement_count(), 0)

    def test_only_successfully_persisted_messages_commit_their_offset(self):
        message = SimpleNamespace(
            topic="irrigation-measurements",
            partition=2,
            offset=7,
            value=json.dumps(self.message()).encode("utf-8"),
        )
        consumer = FakeConsumer([message])

        consume_messages(consumer, self.session_factory)

        self.assertEqual(len(consumer.commits), 1)
        committed_offsets = consumer.commits[0]
        self.assertEqual(
            next(iter(committed_offsets.values())).offset,
            message.offset + 1,
        )

    def test_invalid_payload_does_not_commit_its_offset(self):
        message = SimpleNamespace(
            topic="irrigation-measurements",
            partition=0,
            offset=3,
            value=b"{invalid-json",
        )
        consumer = FakeConsumer([message])

        with self.assertRaises(MessageValidationError):
            consume_messages(consumer, self.session_factory)

        self.assertEqual(consumer.commits, [])

    def test_invalid_json_is_rejected(self):
        with self.assertRaises(MessageValidationError):
            decode_message(b"{invalid-json")

    def test_database_url_requires_non_empty_credentials(self):
        with self.assertRaisesRegex(ValueError, "POSTGRES_PASSWORD"):
            get_database_url(
                {
                    "POSTGRES_USER": "irrigation_user",
                    "POSTGRES_PASSWORD": "",
                    "POSTGRES_DB": "irrigation_db",
                }
            )

    def test_producer_arguments_are_bounded(self):
        self.assertEqual(positive_count("20"), 20)
        self.assertEqual(non_negative_interval("0"), 0)
        for value in ("0", "-1", "invalid"):
            with self.subTest(count=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    positive_count(value)
        for value in ("-1", "nan", "inf", "invalid"):
            with self.subTest(interval=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    non_negative_interval(value)


class FakeConsumer:
    def __init__(self, messages):
        self.messages = messages
        self.commits = []

    def __iter__(self):
        return iter(self.messages)

    def commit(self, offsets):
        self.commits.append(offsets)


if __name__ == "__main__":
    unittest.main()
