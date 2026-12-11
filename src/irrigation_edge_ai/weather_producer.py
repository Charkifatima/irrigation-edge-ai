"""Publication du cache météo vers Kafka."""

import argparse
import csv
import hashlib
import json
import math
import os
import time

from datetime import datetime, timezone
from pathlib import Path

from kafka import KafkaProducer


TOPIC = "raw_data"


def convert_value(value):
    """Convertir une valeur CSV en nombre ou en valeur nulle."""
    if value is None or value.strip() == "":
        return None

    try:
        number = float(value)
        return number if math.isfinite(number) else value
    except ValueError:
        return value


def create_event(row, metadata):
    """Transformer une ligne CSV en événement Kafka."""

    identity = {
        "source": metadata["source"],
        "model": metadata["model"],
        "coordinates": metadata["requested_coordinates"],
        "timezone": metadata["timezone"],
        "observation_date": row["date"],
    }

    event_id = hashlib.sha256(
        json.dumps(identity, sort_keys=True).encode("utf-8")
    ).hexdigest()

    measurements = {
        key: convert_value(value)
        for key, value in row.items()
        if key not in ("date", "missing_variables")
    }

    return {
        "schema_version": 1,
        "event_type": "weather_daily",
        "event_id": event_id,
        **identity,
        "ingested_at_utc": datetime.now(timezone.utc).isoformat(),
        "collection_mode": "cache_replay",
        "data_type": metadata["data_type"],
        "units": metadata["units"],
        "measurements": measurements,
        "missing_variables": [
            field for field in
            (row.get("missing_variables") or "").split(";")
            if field
        ],
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--csv",
        type=Path,
        required=True
    )

    parser.add_argument(
        "--interval",
        type=float,
        default=0.5
    )

    args = parser.parse_args()

    if not math.isfinite(args.interval) or args.interval < 0:
        parser.error("L'intervalle doit être positif ou nul.")

    metadata_path = args.csv.parent / "metadata.json"

    with metadata_path.open(encoding="utf-8") as file:
        metadata = json.load(file)

    producer = KafkaProducer(
        bootstrap_servers=os.getenv(
            "KAFKA_BOOTSTRAP_SERVERS",
            "kafka:9092"
        ),
        key_serializer=lambda key: key.encode("utf-8"),
        value_serializer=lambda value: json.dumps(
            value, allow_nan=False
        ).encode("utf-8"),
        acks="all"
    )

    count = 0

    try:
        with args.csv.open(
            encoding="utf-8", newline=""
        ) as file:

            reader = csv.DictReader(file)

            for row in reader:

                event = create_event(row, metadata)

                producer.send(
                    TOPIC,
                    key=event["event_id"],
                    value=event
                ).get(timeout=30)

                count += 1

                print(
                    f"Événement {count} envoyé : "
                    f"{event['observation_date']}",
                    flush=True
                )

                time.sleep(args.interval)

        producer.flush()

        print(f"Total : {count} événements envoyés.")

    finally:
        producer.close()


if __name__ == "__main__":
    main()
