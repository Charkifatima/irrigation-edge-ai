"""Read model metadata and health-check optional MLOps services."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen


DEFAULT_METRICS_PATH = Path("models/irrigation_proxy/run_metrics.json")
DEFAULT_MLFLOW_URI = "http://127.0.0.1:5001"


@dataclass(frozen=True)
class ModelInfo:
    metadata: dict[str, Any] | None
    error: str | None = None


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
