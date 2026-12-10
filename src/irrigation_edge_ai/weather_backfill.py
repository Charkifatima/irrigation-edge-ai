"""Backfill météo et contrôle de disponibilité TMGROUP-41."""

import argparse
import csv
import json
import math
import time

from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import create_engine, select

from irrigation_edge_ai.config import get_database_url
from irrigation_edge_ai.models import WeatherMeasurement
from irrigation_edge_ai.weather_producer import create_event
from irrigation_edge_ai.weather_validation import validate_event
from irrigation_edge_ai.weather_consumer import persist_event


class BackfillError(Exception):
    """Erreur de disponibilité ou de traitement."""


def expected_dates(start_date, end_date):

    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)

    if start > end:
        raise BackfillError("Période invalide")

    return {
        (start + timedelta(days=i)).isoformat()
        for i in range((end - start).days + 1)
    }


def load_batch(csv_path, start_date, end_date):

    csv_path = Path(csv_path)
    required = expected_dates(start_date, end_date)

    if not csv_path.is_file():
        raise BackfillError("Fichier météo absent")

    metadata_path = csv_path.parent / "metadata.json"

    if not metadata_path.is_file():
        raise BackfillError("Métadonnées absentes")

    metadata = json.loads(
        metadata_path.read_text(encoding="utf-8")
    )

    selected = {}

    with csv_path.open(encoding="utf-8", newline="") as file:

        for row in csv.DictReader(file):

            day = row["date"]

            if day not in required:
                continue

            if day in selected:
                raise BackfillError(
                    f"Date dupliquée dans le CSV : {day}"
                )

            event = create_event(row, metadata)
            selected[day] = validate_event(event)

    missing = required - set(selected)

    if missing:
        raise BackfillError(
            "Dates manquantes : " + ", ".join(sorted(missing))
        )

    return [selected[day] for day in sorted(selected)]


def wait_for_data(
    csv_path,
    start_date,
    end_date,
    timeout=30,
    interval=2,
):

    if (
        not math.isfinite(timeout)
        or not math.isfinite(interval)
        or timeout < 0
        or interval <= 0
    ):
        raise ValueError("Paramètres d'attente invalides")

    deadline = time.monotonic() + timeout

    while True:

        try:
            return load_batch(
                csv_path,
                start_date,
                end_date,
            )

        except BackfillError as exc:

            remaining = deadline - time.monotonic()

            if remaining <= 0:
                raise BackfillError(
                    f"Timeout de disponibilité : {exc}"
                ) from exc

            print(f"ATTENTE : {exc}", flush=True)

            time.sleep(min(interval, remaining))


def check_completion(engine, event_ids):

    expected = set(event_ids)

    if not expected:
        raise BackfillError("Lot attendu vide")

    with engine.connect() as connection:

        query = select(
            WeatherMeasurement.event_id
        ).where(
            WeatherMeasurement.event_id.in_(expected)
        )

        found = set(connection.execute(query).scalars())

    missing = expected - found

    return {
        "expected": len(expected),
        "persisted": len(found),
        "missing": sorted(missing),
        "complete": not missing,
    }


def run_backfill(engine, batch):

    if not batch:
        raise BackfillError("Lot vide")

    inserted = 0
    duplicates = 0

    for event in batch:

        if persist_event(engine, event):
            inserted += 1
        else:
            duplicates += 1

    result = check_completion(
        engine,
        [event["event_id"] for event in batch],
    )

    result["inserted"] = inserted
    result["duplicates"] = duplicates

    if not result["complete"]:
        raise BackfillError(
            f"Lot incomplet : {result}"
        )

    return result


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--csv", required=True)
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--end-date", required=True)
    parser.add_argument("--timeout", type=float, default=30)

    args = parser.parse_args()

    engine = None

    try:

        batch = wait_for_data(
            args.csv,
            args.start_date,
            args.end_date,
            timeout=args.timeout,
        )

        print(f"Lot disponible : {len(batch)} observations")

        engine = create_engine(
            get_database_url(),
            connect_args={"connect_timeout": 5},
        )

        result = run_backfill(engine, batch)

        print(json.dumps(result, indent=2))
        return 0

    except Exception as exc:

        print(f"ECHEC BACKFILL : {exc}")
        return 1

    finally:

        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
