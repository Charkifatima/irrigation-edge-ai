"""Validation du dataset météo historique TMGROUP-14."""

import csv
import hashlib
from datetime import date, timedelta
from pathlib import Path

CSV_PATH = Path(
    "datasets/tmg14/weather_2021_2025.csv"
)

START = date(2021, 1, 1)
END = date(2025, 12, 31)

def main():
    with CSV_PATH.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        columns = reader.fieldnames or []

    dates = [date.fromisoformat(row["date"]) for row in rows]

    expected = {
        START + timedelta(days=i)
        for i in range((END - START).days + 1)
    }

    missing_dates = expected - set(dates)
    extra_dates = set(dates) - expected
    duplicates = len(dates) - len(set(dates))

    missing_values = {
        col: sum(not row[col].strip() for row in rows)
        for col in columns
        if col != "missing_variables"
    }

    checksum = hashlib.sha256(CSV_PATH.read_bytes()).hexdigest()

    print("=== VALIDATION TMGROUP-14 ===")
    print("Observations :", len(rows))
    print("Dates manquantes :", len(missing_dates))
    print("Dates hors période :", len(extra_dates))
    print("Doublons :", duplicates)
    print("Valeurs manquantes :", missing_values)
    print("SHA-256 :", checksum)

    assert len(rows) == 1826
    assert not missing_dates
    assert not extra_dates
    assert duplicates == 0
    assert all(value == 0 for value in missing_values.values())

    print("VALIDATION : OK")

if __name__ == "__main__":
    main()
