"""Read run reports produced by the irrigation_daily_dataops DAG."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any


DEFAULT_REPORTS_PATH = Path(
    "data/airflow/output/reports/irrigation_daily_dataops"
)


@dataclass(frozen=True)
class PipelineRun:
    run_id: str
    issue_date: str | None
    status: str
    execution_at: str | None
    execution_time_source: str
    duration_seconds: float | None
    observations_processed: int | None
    errors: tuple[str, ...]


@dataclass(frozen=True)
class PipelineHistory:
    runs: tuple[PipelineRun, ...]
    errors: tuple[str, ...] = ()

    @property
    def latest(self) -> PipelineRun | None:
        return self.runs[0] if self.runs else None


def load_pipeline_history(report_dir: Path = DEFAULT_REPORTS_PATH) -> PipelineHistory:
    """Load main reports and attach failure details without fabricating fields."""
    try:
        report_paths = sorted(report_dir.glob("*.json"))
    except OSError as error:
        return PipelineHistory((), (f"Lecture des rapports impossible : {error}",))
    if not report_dir.is_dir():
        return PipelineHistory((), (f"Dossier de rapports absent : {report_dir}",))

    runs: list[PipelineRun] = []
    read_errors: list[str] = []
    main_paths = [path for path in report_paths if not path.name.endswith(".failure.json")]
    known_failure_paths: set[Path] = set()

    for path in main_paths:
        try:
            report = _read_object(path)
            failure_path = path.with_name(f"{path.stem}.failure.json")
            failure = None
            if failure_path.exists():
                known_failure_paths.add(failure_path)
                failure = _read_object(failure_path)
            runs.append(_parse_run(report, path, failure))
        except (OSError, ValueError, json.JSONDecodeError) as error:
            read_errors.append(f"{path.name} : {error}")

    for path in report_paths:
        if not path.name.endswith(".failure.json") or path in known_failure_paths:
            continue
        try:
            failure = _read_object(path)
            runs.append(_parse_orphan_failure(failure, path))
        except (OSError, ValueError, json.JSONDecodeError) as error:
            read_errors.append(f"{path.name} : {error}")

    runs.sort(key=_sort_key, reverse=True)
    return PipelineHistory(tuple(runs), tuple(read_errors))


def _read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"JSON invalide ligne {error.lineno}.") from error
    if not isinstance(value, dict):
        raise ValueError("Le rapport JSON doit contenir un objet.")
    return value


def _parse_run(
    report: dict[str, Any],
    path: Path,
    failure: dict[str, Any] | None,
) -> PipelineRun:
    status = report.get("status")
    if status not in {"SUCCESS", "FAILED"}:
        raise ValueError("Le statut du rapport doit être SUCCESS ou FAILED.")
    issue_date = report.get("issue_date")
    if issue_date is not None and not isinstance(issue_date, str):
        raise ValueError("issue_date doit être une chaîne de date.")
    provenance = report.get("provenance")
    if not isinstance(provenance, dict):
        provenance = {}
    execution_at = provenance.get("pipeline_started_at_utc")
    time_source = "début d'exécution déclaré"
    if not isinstance(execution_at, str):
        execution_at = report.get("recorded_at_utc")
        time_source = "horodatage enregistré"
    if not isinstance(execution_at, str) and failure is not None:
        execution_at = failure.get("recorded_at_utc")
        time_source = "horodatage du diagnostic"
    if not isinstance(execution_at, str):
        execution_at = _file_timestamp(path)
        time_source = "horodatage du fichier"

    errors = _report_errors(report.get("errors"))
    if failure is not None:
        detail = failure.get("error")
        task_id = failure.get("task_id")
        if isinstance(detail, str) and detail:
            errors.append(f"{task_id}: {detail}" if task_id else detail)
    errors = list(dict.fromkeys(errors))
    return PipelineRun(
        run_id=_string_value(report.get("run_id")) or path.stem,
        issue_date=issue_date,
        status=status,
        execution_at=execution_at,
        execution_time_source=time_source,
        duration_seconds=_finite_number(report.get("duration_seconds")),
        observations_processed=_integer_value(report.get("observations_processed")),
        errors=tuple(errors),
    )


def _parse_orphan_failure(
    failure: dict[str, Any],
    path: Path,
) -> PipelineRun:
    task_id = failure.get("task_id")
    detail = failure.get("error")
    errors = []
    if isinstance(detail, str) and detail:
        errors.append(f"{task_id}: {detail}" if task_id else detail)
    stem = path.name.removesuffix(".failure.json")
    issue_date, separator, run_id = stem.partition("__")
    return PipelineRun(
        run_id=run_id if separator else stem,
        issue_date=issue_date if separator else None,
        status="FAILED",
        execution_at=_string_value(failure.get("recorded_at_utc")),
        execution_time_source="horodatage du diagnostic",
        duration_seconds=None,
        observations_processed=None,
        errors=tuple(errors),
    )


def _report_errors(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    errors: list[str] = []
    for item in value:
        if isinstance(item, str):
            errors.append(item)
        elif isinstance(item, dict):
            task_id = _string_value(item.get("task_id"))
            detail = _string_value(item.get("error")) or _string_value(
                item.get("exception_type")
            )
            if detail is None:
                detail = _string_value(item.get("state"))
            if detail:
                errors.append(f"{task_id}: {detail}" if task_id else detail)
    return errors


def _string_value(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(float(value)) else None


def _integer_value(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _file_timestamp(path: Path) -> str:
    timestamp = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return timestamp.isoformat()


def _sort_key(run: PipelineRun) -> tuple[str, str, str]:
    return (run.execution_at or "", run.issue_date or "", run.run_id)
