"""Run the existing SQLAlchemy 2 backfill outside the Airflow interpreter."""

import argparse
import json

from sqlalchemy import create_engine

from irrigation_edge_ai.config import get_database_url
from irrigation_edge_ai.weather_backfill import load_batch, run_backfill


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv")
    parser.add_argument("start_date")
    parser.add_argument("end_date")
    args = parser.parse_args()
    batch = load_batch(args.csv, args.start_date, args.end_date)
    engine = create_engine(
        get_database_url(), connect_args={"connect_timeout": 5}
    )
    try:
        result = run_backfill(engine, batch)
        print(json.dumps(result))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
