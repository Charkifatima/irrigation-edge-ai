"""Bounded availability and completion checks for the Airflow DAG."""

from __future__ import annotations

import csv
from datetime import date, timedelta
import json
import os
from pathlib import Path
import subprocess


def expected_days(start: str, end: str) -> set[str]:
    if not isinstance(start, str) or not isinstance(end, str):
        raise ValueError("Dates attendues au format AAAA-MM-JJ.")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end:
        raise ValueError("Dates attendues au format AAAA-MM-JJ.")
    count = (last - first).days + 1
    if not 1 <= count <= 31:
        raise ValueError("Periode invalide : 1 a 31 jours autorises.")
    return {(first + timedelta(days=i)).isoformat() for i in range(count)}


def backfill_period(conf: dict, source: dict) -> tuple[str, str] | None:
    if "backfill_start_date" not in conf and "backfill_end_date" not in conf:
        return None
    start = conf.get("backfill_start_date")
    end = conf.get("backfill_end_date")
    requested = expected_days(start, end)
    available = expected_days(source["period_start"], source["period_end"])
    if not requested <= available:
        raise ValueError("Backfill hors du lot source valide pour ce run.")
    return start, end


def batch_available(source: dict) -> bool:
    expected = expected_days(source["period_start"], source["period_end"])
    csv_path = Path(source["csv_path"])
    metadata_path = Path(source["metadata_path"])
    if not all(p.is_file() for p in (
        csv_path, metadata_path, metadata_path.parent / "response.json"
    )):
        return False
    try:
        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if "date" not in (reader.fieldnames or []):
                raise ValueError("Colonne date absente du cache.")
            days = [row["date"] for row in reader]
    except FileNotFoundError:
        return False
    if len(days) != len(set(days)) or not set(days) <= expected:
        raise ValueError("Dates dupliquees ou hors periode dans le lot.")
    return set(days) == expected


def execute_backfill(source: dict, conf: dict) -> dict:
    period = backfill_period(conf, source)
    if period is None:
        return {"enabled": False}
    start, end = period
    command = [
        os.getenv("TMGROUP41_BACKFILL_PYTHON", "/opt/airflow/tmg41-venv/bin/python"),
        "-m", "irrigation_edge_ai.airflow_backfill_worker",
        source["csv_path"], start, end,
    ]
    result = subprocess.run(
        command, check=False, capture_output=True, text=True, timeout=90
    )
    if result.returncode:
        raise RuntimeError(f"Backfill en echec : {result.stderr.strip()[-2000:]}")
    payload = json.loads(result.stdout)
    count = len(expected_days(start, end))
    if (
        payload.get("complete") is not True
        or payload.get("expected") != count
        or payload.get("persisted") != count
        or payload.get("missing") != []
    ):
        raise ValueError("Lot PostgreSQL incomplet apres backfill.")
    return {
        **payload, "enabled": True, "start_date": start,
        "end_date": end, "watermark": end,
    }


def check_completion(source: dict, loaded: dict, checked: dict,
                     saved: dict, backfill: dict, conf: dict) -> dict:
    expected = expected_days(source["period_start"], source["period_end"])
    days = [row["date"] for row in loaded["rows"]]
    count = len(expected)
    if (
        len(days) != count or set(days) != expected
        or loaded["observations_processed"] != count
        or loaded["last_observation_date"] != source["period_end"]
        or checked["accepted_rows"] != count
        or checked["rejected_rows"] != 0
    ):
        raise ValueError("Lot quotidien incomplet ou rejete.")
    with Path(saved["path"]).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if (
        saved["rows_saved"] != 1 or len(rows) != 1
        or rows[0].get("issue_date") != saved["issue_date"]
        or saved["issue_date"] != loaded["issue_date"]
    ):
        raise ValueError("Dataset final absent ou incomplet.")
    period = backfill_period(conf, source)
    if period is not None:
        wanted = len(expected_days(*period))
        if (
            backfill.get("enabled") is not True
            or backfill.get("expected") != wanted
            or backfill.get("persisted") != wanted
            or backfill.get("complete") is not True
            or backfill.get("missing") != []
            or backfill.get("watermark") != period[1]
        ):
            raise ValueError("Lot PostgreSQL incomplet.")
    elif backfill.get("enabled") is not False:
        raise ValueError("Backfill non demande.")
    return {
        "complete": True, "expected": count, "processed": len(days),
        "watermark": source["period_end"], "rows_saved": 1,
        "backfill": backfill,
    }
