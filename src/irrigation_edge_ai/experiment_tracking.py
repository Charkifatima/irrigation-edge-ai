"""Log real model-training runs to MLflow with a local JSON fallback."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol


DEFAULT_TRACKING_URI = "http://127.0.0.1:5001"
EXPERIMENT_NAME = "Irrigation-Proxy-Forecasting"
MODEL_NAMES = ("linear_regression", "random_forest", "gradient_boosting")

logger = logging.getLogger(__name__)


class _RunInfo(Protocol):
    run_id: str


class _Experiment(Protocol):
    experiment_id: str


class _Run(Protocol):
    info: _RunInfo


class MlflowClient(Protocol):
    def get_experiment_by_name(self, name: str) -> _Experiment | None: ...

    def create_experiment(self, name: str) -> str: ...

    def create_run(self, experiment_id: str, *, tags: dict[str, str]) -> _Run: ...

    def log_param(self, run_id: str, key: str, value: str) -> None: ...

    def log_metric(self, run_id: str, key: str, value: float) -> None: ...

    def log_artifact(
        self, run_id: str, local_path: str, artifact_path: str | None = None
    ) -> None: ...

    def set_terminated(self, run_id: str, status: str) -> None: ...


ClientFactory = Callable[[str], MlflowClient]


def _client_factory() -> ClientFactory | None:
    try:
        from mlflow.tracking import MlflowClient as MlflowClientImpl
    except ModuleNotFoundError as exc:
        if exc.name == "mlflow":
            return None
        raise
    return MlflowClientImpl


def _is_tracking_error(error: Exception) -> bool:
    if isinstance(error, (OSError, ConnectionError, TimeoutError)):
        return True
    try:
        from requests.exceptions import RequestException
    except ModuleNotFoundError:
        pass
    else:
        if isinstance(error, RequestException):
            return True
    try:
        from mlflow.exceptions import MlflowException
    except ModuleNotFoundError:
        return False
    return isinstance(error, MlflowException)


def _json_value(value: Any) -> str:
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if value is None:
        return "unavailable"
    return str(value)


def _run_values(
    model_name: str, run_metrics: Mapping[str, Any]
) -> tuple[dict[str, str], dict[str, float], dict[str, str]]:
    versions = run_metrics["versions"]
    runtime = run_metrics["runtime"]
    input_metadata = run_metrics["input"]
    splits = run_metrics["splits"]
    split_bounds = splits["bounds"]
    split_rows = splits["rows"]
    parameters: dict[str, str] = {
        "algorithm": model_name,
        "seed": str(run_metrics["seed"]),
        "python_version": str(runtime["python"]),
        "scikit_learn_version": str(versions["scikit_learn"]),
        "git_commit": _json_value(run_metrics.get("git_commit")),
        "git_dirty": _json_value(run_metrics.get("git_dirty")),
        "dataset_sha256": str(input_metadata["sha256"]),
        "dataset_origin": str(input_metadata["origin"]),
        "dataset_path": str(input_metadata["path"]),
        "train_start": str(split_bounds["train"][0]),
        "train_end": str(split_bounds["train"][1]),
        "validation_start": str(split_bounds["validation"][0]),
        "validation_end": str(split_bounds["validation"][1]),
        "test_start": str(split_bounds["test"][0]),
        "test_end": str(split_bounds["test"][1]),
        "train_rows": str(split_rows["train"]),
        "validation_rows": str(split_rows["validation"]),
        "test_rows": str(split_rows["test_reserved"]),
        "proxy_type": str(run_metrics["proxy"]["type"]),
        "proxy_version": str(run_metrics["proxy"]["version"]),
        "feature_schema_version": str(run_metrics["feature_schema_version"]),
    }
    for name, value in run_metrics["model_parameters"][model_name].items():
        parameters[f"model.{name}"] = _json_value(value)
    for index, feature in enumerate(run_metrics["feature_schema"]):
        parameters[f"feature_order_{index}"] = str(feature["name"])

    validation = run_metrics["validation_metrics"][model_name]
    metrics = {
        name: float(validation[name])
        for name in (
            "mae_mm_day",
            "rmse_mm_day",
            "fit_seconds",
            "predict_seconds",
        )
    }
    tags = {
        "jira_issue": "TMGROUP-22",
        "run_type": "real-model-training",
        "purpose": "validation-metrics-for-agronomic-proxy",
        "model_name": model_name,
        "target_type": str(run_metrics["proxy"]["type"]),
        "proxy_version": str(run_metrics["proxy"]["version"]),
    }
    return parameters, metrics, tags


def _artifact_specs(
    output_dir: Path, preprocessing_dir: Path
) -> tuple[tuple[Path, str], ...]:
    return (
        (output_dir / "run_metrics.json", "reports"),
        (output_dir / "validation_predictions.csv", "reports"),
        (output_dir / "validation_report.md", "reports"),
        (preprocessing_dir / "dataset_metadata.json", "preprocessing"),
        (preprocessing_dir / "variable_schema.json", "preprocessing"),
        (preprocessing_dir / "temporal_bounds.json", "preprocessing"),
        (preprocessing_dir / "partition_counts.json", "preprocessing"),
        (preprocessing_dir / "preprocessing_pipeline.joblib", "preprocessing"),
    )


def _fallback_record(
    *,
    model_name: str,
    tracking_uri: str,
    error: str,
    run_metrics: Mapping[str, Any],
    parameters: Mapping[str, str],
    metrics: Mapping[str, float],
    tags: Mapping[str, str],
    artifact_specs: tuple[tuple[Path, str], ...],
    output_dir: Path,
    selected_model_path: Path,
) -> Path:
    artifact_entries = [
        {
            "artifact_path": artifact_path,
            "file_name": path.name,
            "local_path": str(path.resolve()),
        }
        for path, artifact_path in artifact_specs
    ]
    if model_name == run_metrics["selected_model"]:
        artifact_entries.append(
            {
                "artifact_path": "model",
                "file_name": selected_model_path.name,
                "local_path": str(selected_model_path.resolve()),
            }
        )

    fallback_dir = output_dir / "mlflow_fallback"
    fallback_dir.mkdir(parents=True, exist_ok=True)
    record_path = fallback_dir / f"{model_name}_run.json"
    record = {
        "experiment_name": EXPERIMENT_NAME,
        "run_name": model_name,
        "status": "offline",
        "tracking_uri": tracking_uri,
        "error": error,
        "parameters": dict(parameters),
        "metrics": dict(metrics),
        "tags": dict(tags),
        "metadata": run_metrics,
        "artifacts": artifact_entries,
    }
    record_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return record_path


def log_training_runs(
    run_metrics: Mapping[str, Any],
    output_dir: Path,
    preprocessing_dir: Path,
    tracking_uri: str | None = None,
    *,
    client_factory: ClientFactory | None = None,
) -> dict[str, Any]:
    """Log each trained model's validation results and available artifacts."""
    uri = (
        tracking_uri
        or os.environ.get("MLFLOW_TRACKING_URI")
        or DEFAULT_TRACKING_URI
    )
    factory = client_factory if client_factory is not None else _client_factory()
    client: MlflowClient | None = None
    connection_error: str | None = None
    experiment_id: str | None = None

    if factory is None:
        connection_error = "Le client MLflow n'est pas installé."
    else:
        try:
            client = factory(uri)
            experiment = client.get_experiment_by_name(EXPERIMENT_NAME)
            experiment_id = (
                experiment.experiment_id
                if experiment is not None
                else client.create_experiment(EXPERIMENT_NAME)
            )
        except Exception as exc:
            if not _is_tracking_error(exc):
                raise
            connection_error = f"{type(exc).__name__}: {exc}"

    artifact_specs = _artifact_specs(output_dir, preprocessing_dir)
    selected_model_path = output_dir / "selected_model.joblib"
    required_artifacts = [
        path for path, _ in artifact_specs
    ] + [selected_model_path]
    missing_artifacts = [str(path) for path in required_artifacts if not path.is_file()]
    if missing_artifacts:
        raise FileNotFoundError(
            "Artefacts de tracking introuvables: " + ", ".join(missing_artifacts)
        )

    runs: dict[str, dict[str, Any]] = {}
    for model_name in MODEL_NAMES:
        parameters, metrics, tags = _run_values(model_name, run_metrics)
        run_id: str | None = None
        if client is not None and experiment_id is not None and connection_error is None:
            try:
                run = client.create_run(experiment_id, tags=tags)
                run_id = run.info.run_id
                for key, value in parameters.items():
                    client.log_param(run_id, key, value)
                for key, value in metrics.items():
                    client.log_metric(run_id, key, value)
                for path, artifact_path in artifact_specs:
                    client.log_artifact(run_id, str(path), artifact_path=artifact_path)
                if model_name == run_metrics["selected_model"]:
                    client.log_artifact(
                        run_id, str(selected_model_path), artifact_path="model"
                    )
                client.set_terminated(run_id, status="FINISHED")
            except Exception as exc:
                if not _is_tracking_error(exc):
                    raise
                connection_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "MLflow indisponible; journalisation locale activée: %s",
                    connection_error,
                )
                if run_id is not None:
                    try:
                        client.set_terminated(run_id, status="FAILED")
                    except Exception as termination_error:
                        if not _is_tracking_error(termination_error):
                            raise

        if run_id is not None and connection_error is None:
            runs[model_name] = {"status": "logged", "run_id": run_id}
        else:
            reason = connection_error or "Client MLflow indisponible."
            fallback_path = _fallback_record(
                model_name=model_name,
                tracking_uri=uri,
                error=reason,
                run_metrics=run_metrics,
                parameters=parameters,
                metrics=metrics,
                tags=tags,
                artifact_specs=artifact_specs,
                output_dir=output_dir,
                selected_model_path=selected_model_path,
            )
            runs[model_name] = {
                "status": "offline",
                "run_id": None,
                "fallback_json": str(fallback_path),
            }

    statuses = {run["status"] for run in runs.values()}
    status = statuses.pop() if len(statuses) == 1 else "partial"
    if connection_error is not None:
        logger.warning(
            "Tracking MLflow non disponible (%s); résultats locaux: %s",
            connection_error,
            output_dir / "mlflow_fallback",
        )
    return {
        "status": status,
        "tracking_uri": uri,
        "experiment_name": EXPERIMENT_NAME,
        "runs": runs,
    }
