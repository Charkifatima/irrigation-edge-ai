import json
import logging
import math
import os
from datetime import datetime, timezone
from typing import TypedDict

from kafka import KafkaConsumer
from kafka.errors import KafkaError
from kafka.structs import OffsetAndMetadata, TopicPartition
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from irrigation_edge_ai.config import get_database_url
from irrigation_edge_ai.models import Measurement, Sensor

LOGGER = logging.getLogger(__name__)
TOPIC = "irrigation-measurements"


class MessageValidationError(ValueError):
    pass


class UnknownSensorError(MessageValidationError):
    pass


class MeasurementPayload(TypedDict):
    device_id: str
    sequence: int
    schema_version: int
    simulated: bool
    timestamp_utc: datetime
    soil_moisture_pct: float
    air_temperature_c: float
    relative_humidity_pct: float


def decode_message(value: bytes) -> object:
    try:
        return json.loads(value.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise MessageValidationError("Message is not valid UTF-8 JSON") from error


def validate_message(data: object) -> MeasurementPayload:
    required_fields = {
        "schema_version",
        "device_id",
        "simulated",
        "sequence",
        "timestamp_utc",
        "soil_moisture_pct",
        "air_temperature_c",
        "relative_humidity_pct",
    }

    if not isinstance(data, dict):
        raise MessageValidationError("Message must be a JSON object")

    missing = required_fields.difference(data)
    if missing:
        raise MessageValidationError(
            "Message is missing required fields: " + ", ".join(sorted(missing))
        )

    schema_version = data["schema_version"]
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version != 1
    ):
        raise MessageValidationError("Unsupported schema_version")

    device_id = data["device_id"]
    if (
        not isinstance(device_id, str)
        or not device_id.strip()
        or device_id != device_id.strip()
        or len(device_id) > 100
    ):
        raise MessageValidationError(
            "device_id must be a non-empty ID of at most 100 characters"
        )

    simulated = data["simulated"]
    if not isinstance(simulated, bool):
        raise MessageValidationError("simulated must be a boolean")

    sequence = data["sequence"]
    if (
        isinstance(sequence, bool)
        or not isinstance(sequence, int)
        or not 1 <= sequence <= 2**31 - 1
    ):
        raise MessageValidationError("sequence must be a positive 32-bit integer")

    raw_timestamp = data["timestamp_utc"]
    if not isinstance(raw_timestamp, str):
        raise MessageValidationError("timestamp_utc must be an ISO-8601 string")
    try:
        timestamp = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    except ValueError as error:
        raise MessageValidationError("timestamp_utc is not valid ISO-8601") from error
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise MessageValidationError("timestamp_utc must include a timezone")

    values: dict[str, float] = {}
    for field in (
        "soil_moisture_pct",
        "air_temperature_c",
        "relative_humidity_pct",
    ):
        value = data[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise MessageValidationError(f"{field} must be a finite number")
        try:
            numeric_value = float(value)
        except OverflowError as error:
            raise MessageValidationError(
                f"{field} must be a finite number"
            ) from error
        if not math.isfinite(numeric_value):
            raise MessageValidationError(f"{field} must be a finite number")
        if field != "air_temperature_c" and not 0 <= numeric_value <= 100:
            raise MessageValidationError(f"{field} must be between 0 and 100")
        values[field] = numeric_value

    return {
        "device_id": device_id,
        "sequence": sequence,
        "schema_version": schema_version,
        "simulated": simulated,
        "timestamp_utc": timestamp.astimezone(timezone.utc),
        **values,
    }


def process_message(
    data: object,
    session_factory: sessionmaker[Session],
) -> bool:
    payload = validate_message(data)
    timestamp = payload["timestamp_utc"]
    sensor_id: int | None = None

    try:
        with session_factory.begin() as session:
            sensor = session.scalar(
                select(Sensor).where(Sensor.device_id == payload["device_id"])
            )
            if sensor is None:
                raise UnknownSensorError(
                    f"Unknown device_id: {payload['device_id']}"
                )
            sensor_id = sensor.id

            identity = (
                Measurement.sensor_id == sensor_id,
                Measurement.sequence == payload["sequence"],
                Measurement.timestamp_utc == timestamp,
            )
            if session.scalar(select(Measurement.id).where(*identity)) is not None:
                return False

            session.add(
                Measurement(
                    sensor_id=sensor_id,
                    timestamp_utc=timestamp,
                    sequence=payload["sequence"],
                    schema_version=payload["schema_version"],
                    simulated=payload["simulated"],
                    soil_moisture_pct=payload["soil_moisture_pct"],
                    air_temperature_c=payload["air_temperature_c"],
                    relative_humidity_pct=payload["relative_humidity_pct"],
                )
            )
        return True
    except IntegrityError:
        if sensor_id is None:
            raise
        with session_factory() as session:
            duplicate = session.scalar(
                select(Measurement.id).where(
                    Measurement.sensor_id == sensor_id,
                    Measurement.sequence == payload["sequence"],
                    Measurement.timestamp_utc == timestamp,
                )
            )
        if duplicate is None:
            raise
        return False


def consume_messages(
    consumer: KafkaConsumer,
    session_factory: sessionmaker[Session],
) -> None:
    for message in consumer:
        process_message(decode_message(message.value), session_factory)
        consumer.commit(
            {
                TopicPartition(message.topic, message.partition):
                    OffsetAndMetadata(message.offset + 1, "", -1)
            }
        )


def main() -> None:
    engine = create_engine(get_database_url())
    session_factory = sessionmaker(engine)
    consumer = None

    try:
        consumer = KafkaConsumer(
            TOPIC,
            bootstrap_servers=os.getenv(
                "KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"
            ),
            auto_offset_reset="earliest",
            enable_auto_commit=False,
            group_id="irrigation-db-writer-v1",
        )
        LOGGER.info("Consumer started; waiting for messages")
        consume_messages(consumer, session_factory)
    except (MessageValidationError, SQLAlchemyError, KafkaError):
        LOGGER.exception(
            "Consumer stopped without committing the failing message"
        )
        raise
    finally:
        if consumer is not None:
            consumer.close()
        engine.dispose()


if __name__ == "__main__":
    main()
