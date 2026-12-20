"""Consommateur Kafka et ETL météorologique - TMGROUP-39."""

import argparse
import json
import os

from datetime import datetime, timezone

from kafka import KafkaConsumer, KafkaProducer
from kafka.structs import OffsetAndMetadata, TopicPartition

from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import insert

from irrigation_edge_ai.config import get_database_url
from irrigation_edge_ai.models import WeatherMeasurement
from irrigation_edge_ai.weather_validation import (
    WeatherValidationError,
    validate_event,
)


RAW_TOPIC = "raw_data"
PROCESSED_TOPIC = "processed_data"
ANOMALIES_TOPIC = "anomalies"

GROUP_ID = "weather-etl-v1"


# 1. Enregistrer les données dans PostgreSQL
def persist_event(engine, data):

    statement = insert(
        WeatherMeasurement.__table__
    ).values(**data)

    statement = statement.on_conflict_do_nothing(
        index_elements=["event_id"]
    )

    statement = statement.returning(
        WeatherMeasurement.event_id
    )

    with engine.begin() as connection:
        result = connection.execute(statement)

        return result.scalar_one_or_none() is not None


# 2. Confirmer le traitement du message Kafka
def commit_message(consumer, message):

    partition = TopicPartition(
        message.topic,
        message.partition,
    )

    consumer.commit({
        partition: OffsetAndMetadata(
            message.offset + 1,
            "",
            -1,
        )
    })


# 3. Publier un message vers Kafka
def publish_event(producer, topic, key, event):

    producer.send(
        topic,
        key=key,
        value=event,
    ).get(timeout=30)


# 4. Traiter un message
def process_message(engine, producer, consumer, message):

    try:
        event = json.loads(
            message.value.decode("utf-8")
        )

        data = validate_event(event)

    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        WeatherValidationError,
    ) as error:

        anomaly_id = (
            f"{message.topic}:"
            f"{message.partition}:"
            f"{message.offset}"
        )

        anomaly = {
            "anomaly_id": anomaly_id,
            "reason": str(error),
            "source_topic": message.topic,
            "partition": message.partition,
            "offset": message.offset,
            "detected_at_utc": datetime.now(
                timezone.utc
            ).isoformat(),
            "raw_message": message.value.decode(
                "utf-8",
                errors="replace",
            ),
        }

        publish_event(
            producer,
            ANOMALIES_TOPIC,
            anomaly_id,
            anomaly,
        )

        commit_message(consumer, message)

        print(
            f"ANOMALIE : {error}",
            flush=True,
        )

        return

    # Insertion dans PostgreSQL
    inserted = persist_event(engine, data)

    # Préparation du message traité
    processed = {
        **data,
        "schema_version": 1,
        "event_type": "weather_daily_processed",
        "observation_date": data[
            "observation_date"
        ].isoformat(),
        "ingested_at_utc": data[
            "ingested_at_utc"
        ].isoformat(),
        "processed_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
    }

    # Publication vers processed_data
    publish_event(
        producer,
        PROCESSED_TOPIC,
        data["event_id"],
        processed,
    )

    # Confirmer seulement après le traitement
    commit_message(consumer, message)

    if inserted:
        print(
            f"INSÉRÉ : {data['observation_date']} "
            f"| Déficit : "
            f"{data['climatic_deficit_mm']} mm",
            flush=True,
        )
    else:
        print(
            f"DOUBLON IGNORÉ : "
            f"{data['observation_date']}",
            flush=True,
        )


# 5. Programme principal
def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--max-messages",
        type=int,
        default=None,
    )
    parser.add_argument(
        "--group-id",
        default=os.getenv("KAFKA_CONSUMER_GROUP", GROUP_ID),
    )
    parser.add_argument(
        "--auto-offset-reset",
        choices=("earliest", "latest"),
        default=os.getenv("KAFKA_AUTO_OFFSET_RESET", "earliest"),
    )

    args = parser.parse_args()

    if args.max_messages is not None and args.max_messages <= 0:
        parser.error("--max-messages doit être positif")
    if not args.group_id.strip():
        parser.error("--group-id ne peut pas être vide")

    bootstrap_servers = os.getenv(
        "KAFKA_BOOTSTRAP_SERVERS",
        "kafka:9092",
    )

    engine = create_engine(
        get_database_url()
    )

    consumer = KafkaConsumer(
        RAW_TOPIC,
        bootstrap_servers=bootstrap_servers,
        group_id=args.group_id,
        auto_offset_reset=args.auto_offset_reset,
        enable_auto_commit=False,
    )

    producer = KafkaProducer(
        bootstrap_servers=bootstrap_servers,
        key_serializer=lambda key: key.encode("utf-8"),
        value_serializer=lambda value: json.dumps(
            value,
            allow_nan=False,
        ).encode("utf-8"),
        acks="all",
    )

    count = 0

    print(
        "Consommateur météo démarré...",
        flush=True,
    )

    try:
        for message in consumer:

            process_message(
                engine,
                producer,
                consumer,
                message,
            )

            count += 1

            if (
                args.max_messages is not None
                and count >= args.max_messages
            ):
                break

    except KeyboardInterrupt:
        print("Arrêt du consommateur.")

    finally:
        consumer.close()
        producer.close()
        engine.dispose()

        print(
            f"Total des messages traités : {count}"
        )


if __name__ == "__main__":
    main()
