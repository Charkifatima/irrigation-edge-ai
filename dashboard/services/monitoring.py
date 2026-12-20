"""Read model metadata and health-check optional MLOps services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_METRICS_PATH = Path("models/irrigation_proxy/run_metrics.json")
DEFAULT_MLFLOW_URI = "http://127.0.0.1:5001"
DEFAULT_EDGE_API_URL = "http://127.0.0.1:8000"


@dataclass(frozen=True)
class ModelInfo:
    metadata: dict[str, Any] | None
    error: str | None = None


class EdgeAPIError(ValueError):
    """The Edge API could not return a valid prediction."""


def load_model_info(path: Path = DEFAULT_METRICS_PATH) -> ModelInfo:
    """Load only recorded training metadata; never synthesize metrics."""
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return ModelInfo(None, str(error))
    if not isinstance(metadata, dict):
        return ModelInfo(None, "Le fichier de métadonnées doit contenir un objet JSON.")
    return ModelInfo(metadata)


def check_service_health(url: str, *, timeout: float = 2.0) -> tuple[bool, str]:
    """Check a service health URL and return an explicit status."""
    try:
        with urlopen(url, timeout=timeout) as response:
            if 200 <= response.status < 300:
                return True, "Disponible"
            return False, f"Réponse HTTP {response.status}"
    except (URLError, TimeoutError, OSError) as error:
        return False, str(error)


def mlflow_health(tracking_uri: str | None = None) -> tuple[bool, str]:
    base_url = (tracking_uri or DEFAULT_MLFLOW_URI).rstrip("/")
    return check_service_health(f"{base_url}/health")


def edge_api_health(
    base_url: str | None = None,
    *,
    timeout: float = 2.0,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Check Edge /health and require its ready model-version contract."""
    url = f"{(base_url or DEFAULT_EDGE_API_URL).rstrip('/')}/health"
    try:
        with urlopen(url, timeout=timeout) as response:
            if not 200 <= response.status < 300:
                return False, f"Réponse HTTP {response.status}", None
            payload = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
        return False, str(error), None
    if not isinstance(payload, dict):
        return False, "Réponse /health invalide.", None
    if payload.get("status") != "ready":
        return False, "L'API Edge n'est pas prête.", payload
    model_version = payload.get("model_version")
    if not isinstance(model_version, str) or not model_version.strip():
        return False, "La version du modèle est absente de /health.", payload
    return True, "Disponible", payload


def predict_with_edge_api(
    features: dict[str, Any],
    base_url: str | None = None,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Call Edge /predict with the already validated 24-feature input."""
    url = f"{(base_url or DEFAULT_EDGE_API_URL).rstrip('/')}/predict"
    request = Request(
        url,
        data=json.dumps(features, allow_nan=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            if not 200 <= response.status < 300:
                raise EdgeAPIError(f"Réponse HTTP {response.status} de /predict.")
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = error.read(2048).decode("utf-8", errors="replace")
        raise EdgeAPIError(
            f"L'API Edge /predict a répondu HTTP {error.code}: {detail}"
        ) from error
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
        raise EdgeAPIError(f"Échec de l'appel à l'API Edge /predict: {error}") from error
    if not isinstance(payload, dict):
        raise EdgeAPIError("La réponse /predict doit être un objet JSON.")
    value = payload.get("prediction_mm_day")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EdgeAPIError("La réponse /predict ne contient pas une valeur numérique.")
    if not math.isfinite(float(value)):
        raise EdgeAPIError("La réponse /predict contient une valeur non finie.")
    if (
        payload.get("unit") != "mm/jour"
        or type(payload.get("horizon_days")) is not int
        or payload["horizon_days"] != 1
        or float(value) < 0
    ):
        raise EdgeAPIError("L'unité ou l'horizon de /predict est incompatible.")
    for field in (
        "algorithm",
        "model_version",
        "source",
        "target",
        "target_status",
    ):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            raise EdgeAPIError(f"La provenance {field} est absente de /predict.")
    return payload


def load_mlflow_run(
    tracking_uri: str | None,
    run_id: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read the recorded MLflow run; do not infer missing run data."""
    if not run_id:
        return None, "Aucun run_id MLflow enregistré pour ce modèle."
    try:
        from mlflow.exceptions import MlflowException
        from mlflow.tracking import MlflowClient
    except ImportError as error:
        return None, str(error)

    try:
        client = MlflowClient(tracking_uri=tracking_uri or DEFAULT_MLFLOW_URI)
        run = client.get_run(run_id)
        experiment = client.get_experiment(run.info.experiment_id)
    except (MlflowException, OSError, ValueError) as error:
        return None, str(error)

    start_time = run.info.start_time
    return (
        {
            "run_id": run.info.run_id,
            "status": run.info.status,
            "start_time": (
                None
                if start_time is None
                else datetime.fromtimestamp(
                    start_time / 1000, tz=timezone.utc
                ).isoformat()
            ),
            "experiment_name": (
                experiment.name if experiment is not None else "Non disponible"
            ),
            "metrics": dict(run.data.metrics),
            "params": dict(run.data.params),
        },
        None,
    )
