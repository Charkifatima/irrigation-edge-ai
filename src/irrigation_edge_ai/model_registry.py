"""Governed MLflow Model Registry operations for the J+1 proxy model."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Mapping, Protocol, Sequence

from .experiment_tracking import DEFAULT_TRACKING_URI
from .temporal_preprocessing import FEATURE_SCHEMA_VERSION, TARGET_COLUMN
from .weather_features import FEATURE_COLUMNS, build_weather_features


REGISTERED_MODEL_NAME = "irrigation-j1-proxy"
EXPERIMENTAL_MODEL_SUFFIX = "-experimental"
GOVERNANCE_EXPERIMENT = "Irrigation-Proxy-Registry-Governance"
TARGET_UNIT = "mm/jour"
READY = "READY"


class RegistryError(RuntimeError):
    """A model Registry operation failed validation or MLflow access."""


class MlflowClientProtocol(Protocol):
    def get_run(self, run_id: str) -> Any: ...

    def download_artifacts(self, run_id: str, path: str, dst_path: str) -> str: ...

    def create_registered_model(
        self, name: str, tags: dict[str, str] | None = None
    ) -> Any: ...

    def get_registered_model(self, name: str) -> Any: ...

    def create_model_version(
        self,
        name: str,
        source: str,
        run_id: str | None = None,
        tags: dict[str, str] | None = None,
        model_id: str | None = None,
    ) -> Any: ...

    def get_model_version(self, name: str, version: str) -> Any: ...

    def get_model_version_by_alias(self, name: str, alias: str) -> Any: ...

    def set_registered_model_alias(
        self, name: str, alias: str, version: str
    ) -> None: ...

    def set_model_version_tag(
        self, name: str, version: str, key: str, value: str
    ) -> None: ...

    def search_model_versions(self, filter_string: str) -> Sequence[Any]: ...

    def create_experiment(self, name: str) -> str: ...

    def get_experiment_by_name(self, name: str) -> Any | None: ...

    def create_run(self, experiment_id: str, tags: dict[str, str]) -> Any: ...

    def log_param(self, run_id: str, key: str, value: str) -> None: ...

    def set_terminated(self, run_id: str, status: str) -> None: ...


@dataclass(frozen=True)
class LoadedChampion:
    model: Any
    model_name: str
    version: str
    source_training_run_id: str
    algorithm: str
    target: str
    target_status: str
    feature_names: tuple[str, ...]


def _client(tracking_uri: str | None = None) -> MlflowClientProtocol:
    try:
        from mlflow.tracking import MlflowClient
    except ModuleNotFoundError as exc:
        if exc.name == "mlflow":
            raise RegistryError(
                'Installer MLflow avec `python -m pip install -e ".[registry]"`.'
            ) from exc
        raise
    return MlflowClient(tracking_uri=tracking_uri or _tracking_uri())


def _tracking_uri(tracking_uri: str | None = None) -> str:
    return tracking_uri or os.environ.get("MLFLOW_TRACKING_URI") or DEFAULT_TRACKING_URI


def _nonempty(value: object, label: str) -> str:
    result = str(value).strip()
    if not result or result.lower() in {"none", "unavailable"}:
        raise RegistryError(f"Métadonnée obligatoire absente: {label}.")
    return result


def _version_tag(version: Any, tag: str) -> str:
    tags = getattr(version, "tags", {}) or {}
    try:
        return str(tags[tag])
    except KeyError as exc:
        raise RegistryError(
            f"Le tag obligatoire {tag!r} est absent de la version."
        ) from exc


def _schema_version(version: Any) -> int:
    try:
        return int(_version_tag(version, "schema_version"))
    except ValueError as exc:
        raise RegistryError("Version de schéma Registry invalide.") from exc


def _feature_schema_sha256(feature_names: Sequence[str]) -> str:
    canonical = json.dumps(
        list(feature_names),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _decision_reference(value: object, label: str) -> str:
    reference = _nonempty(value, label)
    if not reference.upper().startswith("TMGROUP-20:"):
        raise RegistryError(
            f"{label} doit identifier une décision TMGROUP-20 vérifiée."
        )
    return reference


def _require_business_approval(version: Any, model_name: str) -> None:
    if model_name.endswith(EXPERIMENTAL_MODEL_SUFFIX):
        return
    if _version_tag(version, "approval_status") != "approved":
        raise RegistryError("Version métier sans approbation TMGROUP-20.")
    _decision_reference(
        _version_tag(version, "approval_reference"),
        "approval_reference",
    )


def _validate_model_name(name: str) -> None:
    if not name or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise RegistryError("Nom de registered model invalide.")


def _source_artifacts(
    client: MlflowClientProtocol, run_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        import joblib
    except ModuleNotFoundError as exc:
        if exc.name == "joblib":
            raise RegistryError(
                'Installer les dépendances ML avec `python -m pip install -e ".[ml]"`.'
            ) from exc
        raise

    with tempfile.TemporaryDirectory(prefix="irrigation-registry-") as directory:
        model_path = Path(
            client.download_artifacts(
                run_id,
                "model/selected_model.joblib",
                dst_path=directory,
            )
        )
        metrics_path = Path(
            client.download_artifacts(
                run_id,
                "reports/run_metrics.json",
                dst_path=directory,
            )
        )
        try:
            artifact = joblib.load(model_path)
        except Exception as exc:
            raise RegistryError(
                f"Artefact joblib invalide pour le run {run_id}."
            ) from exc
        try:
            metadata = json.loads(metrics_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RegistryError(
                f"run_metrics.json illisible pour le run {run_id}."
            ) from exc
    if not isinstance(artifact, dict) or not isinstance(metadata, dict):
        raise RegistryError("Le run ne contient pas les métadonnées attendues.")
    return artifact, metadata


def _verify_source_run(
    client: MlflowClientProtocol, run_id: str
) -> tuple[Any, dict[str, Any], dict[str, Any], dict[str, str]]:
    try:
        run = client.get_run(run_id)
    except Exception as exc:
        raise RegistryError(f"Impossible de lire le run MLflow {run_id}.") from exc
    if getattr(run.info, "status", None) != "FINISHED":
        raise RegistryError(f"Le run {run_id} doit être FINISHED.")

    data = run.data
    tags = dict(data.tags)
    params = dict(data.params)
    if tags.get("run_type") != "real-model-training":
        raise RegistryError("Le run source n'est pas marqué real-model-training.")
    try:
        artifact, metadata = _source_artifacts(client, run_id)
    except RegistryError:
        raise
    except Exception as exc:
        raise RegistryError(
            f"Artefact de modèle ou rapport absent pour le run {run_id}."
        ) from exc

    selected_name = _nonempty(metadata.get("selected_model"), "selected_model")
    artifact_model_name = _nonempty(artifact.get("model_name"), "model_name")
    if selected_name != artifact_model_name:
        raise RegistryError("L'algorithme de l'artefact ne correspond au run.")
    if (
        tags.get("model_name") != selected_name
        or params.get("algorithm") != selected_name
    ):
        raise RegistryError(
            "Le run, les tags et l'artefact ne désignent pas le même modèle."
        )

    input_metadata = metadata.get("input")
    if not isinstance(input_metadata, dict):
        raise RegistryError("La provenance dataset du run est absente.")
    dataset_sha256 = _nonempty(input_metadata.get("sha256"), "dataset_sha256")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", dataset_sha256):
        raise RegistryError(
            "Le SHA-256 du dataset doit contenir 64 caractères hexadécimaux."
        )
    if params.get("dataset_sha256") != dataset_sha256:
        raise RegistryError("Le SHA-256 du run ne correspond pas à son rapport.")

    seed = _nonempty(metadata.get("seed"), "seed")
    if params.get("seed") != seed or str(artifact.get("seed")) != seed:
        raise RegistryError("La seed du run, du rapport et du modèle diffère.")
    commit = _nonempty(metadata.get("git_commit"), "git_commit")
    if params.get("git_commit") != commit:
        raise RegistryError("Le commit Git du run ne correspond pas au rapport.")

    if (
        metadata.get("target") != TARGET_COLUMN
        or artifact.get("target") != TARGET_COLUMN
    ):
        raise RegistryError("La cible du modèle n'est pas le proxy J+1 attendu.")
    target_status = str(artifact.get("target_status", ""))
    if "proxy" not in target_status.lower():
        raise RegistryError("Le modèle ne déclare pas explicitement une cible proxy.")
    proxy = metadata.get("proxy")
    if not isinstance(proxy, dict) or proxy.get("unit") != TARGET_UNIT:
        raise RegistryError(f"L'unité cible doit être {TARGET_UNIT}.")

    schema_version = metadata.get("feature_schema_version")
    feature_names = tuple(artifact.get("feature_names", ()))
    schema = artifact.get("input_schema")
    metadata_schema = metadata.get("feature_schema")
    if (
        schema_version != FEATURE_SCHEMA_VERSION
        or artifact.get("schema_version") != FEATURE_SCHEMA_VERSION
        or feature_names != FEATURE_COLUMNS
        or not isinstance(schema, list)
        or not isinstance(metadata_schema, list)
        or schema != metadata_schema
        or any(not isinstance(item, dict) for item in schema)
        or tuple(item["name"] for item in schema) != FEATURE_COLUMNS
    ):
        raise RegistryError("Schéma d'entrées du modèle incompatible.")
    model = artifact.get("model")
    if model is None or not callable(getattr(model, "predict", None)):
        raise RegistryError("L'artefact ne contient pas de modèle prédictif.")

    validation = metadata.get("validation_metrics")
    if not isinstance(validation, dict) or selected_name not in validation:
        raise RegistryError("Les métriques de validation du modèle sont absentes.")
    validation_metrics = validation[selected_name]
    metrics: dict[str, str] = {}
    for metric_name in ("mae_mm_day", "rmse_mm_day"):
        value = data.metrics.get(metric_name)
        expected = validation_metrics.get(metric_name)
        if value is None or expected is None:
            raise RegistryError(f"Métrique de validation absente: {metric_name}.")
        if not math.isfinite(float(value)) or float(value) < 0:
            raise RegistryError(f"Métrique de validation invalide: {metric_name}.")
        if not math.isclose(float(value), float(expected), rel_tol=1e-9, abs_tol=1e-12):
            raise RegistryError(f"Métrique MLflow incohérente: {metric_name}.")
        metrics[metric_name] = format(float(value), ".17g")

    provenance = {
        "source_training_run_id": run_id,
        "algorithm": selected_name,
        "dataset_sha256": dataset_sha256.lower(),
        "seed": seed,
        "git_commit": commit,
        "schema_version": str(schema_version),
        "feature_names_json": json.dumps(feature_names, ensure_ascii=False),
        "target": TARGET_COLUMN,
        "target_unit": TARGET_UNIT,
        "target_status": target_status,
        **metrics,
    }
    return run, artifact, metadata, provenance


def _ensure_registered_model(
    client: MlflowClientProtocol,
    name: str,
    *,
    registry_environment: str,
) -> None:
    try:
        existing = client.get_registered_model(name)
    except Exception as exc:
        if getattr(exc, "error_code", None) != "RESOURCE_DOES_NOT_EXIST":
            raise
    else:
        existing_tags = dict(getattr(existing, "tags", {}) or {})
        if existing_tags.get("registry_environment") != registry_environment:
            raise RegistryError(
                f"Le registered model {name} existe avec un environnement différent."
            )
        return
    try:
        client.create_registered_model(
            name,
            tags={
                "jira_issue": "TMGROUP-42",
                "registry_environment": registry_environment,
                "target": TARGET_COLUMN,
                "target_unit": TARGET_UNIT,
            },
        )
    except Exception as exc:
        error_code = getattr(exc, "error_code", None)
        if error_code not in {"RESOURCE_ALREADY_EXISTS", "ALREADY_EXISTS"}:
            raise


def _log_registry_model(
    model: Any,
    *,
    tracking_uri: str,
    registered_model_name: str,
    provenance: Mapping[str, str],
) -> tuple[str, str, str | None]:
    try:
        import mlflow
        import mlflow.sklearn
        from mlflow.models.signature import ModelSignature
        from mlflow.types.schema import ColSpec, Schema
        import pandas as pd
        import sklearn
    except ModuleNotFoundError as exc:
        if exc.name == "mlflow" or str(exc.name).startswith("mlflow."):
            raise RegistryError(
                "La conversion nécessite MLflow complet; installer `.[registry]`."
            ) from exc
        raise

    mlflow.set_tracking_uri(tracking_uri)
    feature_names = json.loads(provenance["feature_names_json"])
    columns = [
        ColSpec("string" if name == "season" else "double", name=name)
        for name in feature_names
    ]
    signature = ModelSignature(
        inputs=Schema(columns),
        outputs=Schema([ColSpec("double")]),
    )
    input_example = pd.DataFrame(
        [{name: ("hiver" if name == "season" else 0.0) for name in feature_names}],
        columns=feature_names,
    )
    model_metadata = {
        **dict(provenance),
        "jira_issue": "TMGROUP-42",
        "registry_environment": (
            "non-production"
            if registered_model_name.endswith(EXPERIMENTAL_MODEL_SUFFIX)
            else "governed"
        ),
    }
    run_tags = {
        "jira_issue": "TMGROUP-42",
        "run_type": "registry-model-packaging",
        "source_training_run_id": provenance["source_training_run_id"],
        "dataset_sha256": provenance["dataset_sha256"],
    }
    with mlflow.start_run(
        run_name=f"registry-{provenance['algorithm']}-seed-{provenance['seed']}",
        tags=run_tags,
    ) as packaging_run:
        for key in ("seed", "algorithm", "dataset_sha256", "git_commit"):
            mlflow.log_param(key, provenance[key])
        model_info = mlflow.sklearn.log_model(
            sk_model=model,
            name="registry_model",
            signature=signature,
            input_example=input_example,
            metadata=model_metadata,
            serialization_format="skops",
            skops_trusted_types=[
                "numpy.dtype",
                "sklearn.tree._tree.Tree",
            ],
            pip_requirements=[
                f"scikit-learn=={sklearn.__version__}",
                f"pandas=={pd.__version__}",
                "skops",
            ],
        )
        run_id = packaging_run.info.run_id
    model_uri = getattr(model_info, "model_uri", None)
    if not isinstance(model_uri, str) or not model_uri:
        raise RegistryError("MLflow n'a pas retourné d'URI pour le modèle loggé.")
    model_id = getattr(model_info, "model_id", None)
    if model_id is not None:
        model_id = _nonempty(model_id, "model_id")
    return run_id, model_uri, model_id


def _ready_version(
    client: MlflowClientProtocol,
    name: str,
    version: Any,
    *,
    timeout_seconds: float,
) -> Any:
    number = str(version.version)
    deadline = time.monotonic() + timeout_seconds
    current = version
    while str(getattr(current, "status", "")) == "PENDING_REGISTRATION":
        if time.monotonic() >= deadline:
            raise RegistryError(f"Version {name}/{number} non prête avant timeout.")
        time.sleep(1)
        current = client.get_model_version(name, number)
    if str(getattr(current, "status", "")) != READY:
        message = getattr(current, "status_message", None)
        raise RegistryError(
            f"Version {name}/{number} non utilisable "
            f"({getattr(current, 'status', 'état inconnu')}): {message or 'sans détail'}"
        )
    return current


def register_trained_run(
    run_id: str,
    *,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    tracking_uri: str | None = None,
    client: MlflowClientProtocol | None = None,
    registry_environment: str | None = None,
    registration_timeout_seconds: float = 300,
) -> dict[str, Any]:
    """Package a real finished training run as one valid MLflow Model version."""
    _validate_model_name(registered_model_name)
    if not run_id.strip():
        raise RegistryError("Le run_id source est obligatoire.")
    environment = registry_environment or (
        "non-production"
        if registered_model_name.endswith(EXPERIMENTAL_MODEL_SUFFIX)
        else "governed"
    )
    if environment not in {"governed", "non-production"}:
        raise RegistryError(
            "L'environnement Registry doit être gouverné ou non-production."
        )
    expected_environment = (
        "non-production"
        if registered_model_name.endswith(EXPERIMENTAL_MODEL_SUFFIX)
        else "governed"
    )
    if environment != expected_environment:
        raise RegistryError(
            "L'environnement Registry doit correspondre au nom du modèle."
        )
    registry_client = client or _client(tracking_uri)
    _, artifact, _, provenance = _verify_source_run(registry_client, run_id)
    _ensure_registered_model(
        registry_client,
        registered_model_name,
        registry_environment=environment,
    )
    uri = _tracking_uri(tracking_uri)
    packaging_run_id, model_uri, model_id = _log_registry_model(
        artifact["model"],
        tracking_uri=uri,
        registered_model_name=registered_model_name,
        provenance=provenance,
    )
    version_tags = {
        **{
            key: value
            for key, value in provenance.items()
            if key != "feature_names_json"
        },
        "feature_schema_sha256": _feature_schema_sha256(
            json.loads(provenance["feature_names_json"])
        ),
        "jira_issue": "TMGROUP-42",
        "registered_at_utc": datetime.now(timezone.utc).isoformat(),
        "integrity": "pending-verification",
        "approval_status": "pending",
        "registry_environment": environment,
        "packaging_run_id": packaging_run_id,
    }
    created = registry_client.create_model_version(
        name=registered_model_name,
        source=model_uri,
        run_id=packaging_run_id,
        tags=version_tags,
        model_id=model_id,
    )
    version = _ready_version(
        registry_client,
        registered_model_name,
        created,
        timeout_seconds=registration_timeout_seconds,
    )
    loaded_model = _load_sklearn_model(
        f"models:/{registered_model_name}/{version.version}",
        tracking_uri=uri,
    )
    loaded = _loaded_version(
        loaded_model,
        registered_model_name,
        version,
        require_integrity=False,
    )
    probe_prediction = _probe_loaded_model(loaded)
    registry_client.set_model_version_tag(
        registered_model_name,
        str(version.version),
        "integrity",
        "verified",
    )
    version = registry_client.get_model_version(
        registered_model_name, str(version.version)
    )
    return {
        "name": registered_model_name,
        "version": str(version.version),
        "source": str(version.source),
        "packaging_run_id": packaging_run_id,
        "source_training_run_id": run_id,
        "probe_prediction_mm_day": probe_prediction,
        "tags": dict(version.tags),
    }


def _get_version(client: MlflowClientProtocol, name: str, version: int | str) -> Any:
    if not str(version).isdigit() or int(version) < 1:
        raise RegistryError(f"Numéro de version invalide: {version}.")
    try:
        result = client.get_model_version(name, str(version))
    except Exception as exc:
        raise RegistryError(f"Version inexistante: {name}/{version}.") from exc
    if str(result.version) != str(version):
        raise RegistryError(f"Version inexistante: {name}/{version}.")
    return _ready_version(client, name, result, timeout_seconds=0)


def list_versions(
    *,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    client: MlflowClientProtocol | None = None,
    tracking_uri: str | None = None,
) -> list[dict[str, Any]]:
    """List actual versions and their training provenance without inferred values."""
    _validate_model_name(registered_model_name)
    registry_client = client or _client(tracking_uri)
    try:
        versions = registry_client.search_model_versions(
            f"name = '{registered_model_name}'"
        )
    except Exception as exc:
        raise RegistryError(f"Impossible de lister {registered_model_name}.") from exc
    return [
        inspect_version(
            version.version,
            registered_model_name=registered_model_name,
            client=registry_client,
            tracking_uri=tracking_uri,
        )
        for version in sorted(versions, key=lambda item: int(item.version))
    ]


def inspect_version(
    version: int | str,
    *,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    client: MlflowClientProtocol | None = None,
    tracking_uri: str | None = None,
) -> dict[str, Any]:
    _validate_model_name(registered_model_name)
    registry_client = client or _client(tracking_uri)
    if not str(version).isdigit() or int(version) < 1:
        raise RegistryError(f"Numéro de version invalide: {version}.")
    try:
        model_version = registry_client.get_model_version(
            registered_model_name, str(version)
        )
    except Exception as exc:
        raise RegistryError(
            f"Version inexistante: {registered_model_name}/{version}."
        ) from exc
    tags = dict(model_version.tags)
    return {
        "name": registered_model_name,
        "version": str(model_version.version),
        "status": str(model_version.status),
        "source": str(model_version.source),
        "packaging_run_id": getattr(model_version, "run_id", None),
        "source_training_run_id": tags.get("source_training_run_id"),
        "creation_timestamp": getattr(model_version, "creation_timestamp", None),
        "dataset_sha256": tags.get("dataset_sha256"),
        "schema_version": tags.get("schema_version"),
        "feature_names": (
            list(FEATURE_COLUMNS)
            if tags.get("feature_schema_sha256")
            == _feature_schema_sha256(FEATURE_COLUMNS)
            else None
        ),
        "seed": tags.get("seed"),
        "algorithm": tags.get("algorithm"),
        "metrics": {key: tags.get(key) for key in ("mae_mm_day", "rmse_mm_day")},
        "tags": tags,
    }


def _alias_version(client: MlflowClientProtocol, name: str, alias: str) -> Any | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", alias):
        raise RegistryError(f"Alias invalide: {alias}.")
    try:
        return client.get_model_version_by_alias(name, alias)
    except Exception as exc:
        error_code = getattr(exc, "error_code", None)
        error_details = getattr(exc, "json", None)
        error_message = (
            error_details.get("message")
            if isinstance(error_details, Mapping)
            else str(exc)
        )
        if (
            error_code == "INVALID_PARAMETER_VALUE"
            and error_message
            == f"Registered model alias {alias} not found."
        ):
            return None
        if (
            error_code == "RESOURCE_DOES_NOT_EXIST"
            or getattr(exc, "status_code", None) == 404
        ):
            return None
        raise RegistryError(f"Impossible de résoudre l'alias {alias!r}.") from exc


def _record_governance_event(
    client: MlflowClientProtocol, *, event: Mapping[str, str]
) -> str:
    experiment = client.get_experiment_by_name(GOVERNANCE_EXPERIMENT)
    experiment_id = (
        experiment.experiment_id
        if experiment is not None
        else client.create_experiment(GOVERNANCE_EXPERIMENT)
    )
    run = client.create_run(
        experiment_id,
        tags={
            "jira_issue": "TMGROUP-42",
            "run_type": "registry-governance-event",
            "action": event["action"],
            "registered_model_name": event["name"],
            "actor": event["actor"],
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        },
    )
    run_id = run.info.run_id
    try:
        for key, value in event.items():
            client.log_param(run_id, key, value)
    finally:
        client.set_terminated(run_id, status="FINISHED")
    return run_id


def set_candidate(
    version: int | str,
    *,
    actor: str,
    approval_status: str = "pending",
    approval_reference: str | None = None,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    expected_candidate_version: int | str | None = None,
    client: MlflowClientProtocol | None = None,
    tracking_uri: str | None = None,
) -> dict[str, Any]:
    _validate_model_name(registered_model_name)
    actor = _nonempty(actor, "actor")
    if approval_status not in {"pending", "approved"}:
        raise RegistryError("approval_status doit être pending ou approved.")
    if approval_status == "approved":
        _decision_reference(approval_reference, "approval_reference")
    registry_client = client or _client(tracking_uri)
    target = _get_version(registry_client, registered_model_name, version)
    _version_tag(target, "source_training_run_id")
    _version_tag(target, "dataset_sha256")
    _version_tag(target, "schema_version")
    if _version_tag(target, "integrity") != "verified":
        raise RegistryError("Intégrité de la version candidate non vérifiée.")
    if _version_tag(target, "target") != TARGET_COLUMN:
        raise RegistryError("Cible candidate incompatible.")
    if _version_tag(target, "target_unit") != TARGET_UNIT:
        raise RegistryError("Unité candidate incompatible.")
    if _schema_version(target) != FEATURE_SCHEMA_VERSION:
        raise RegistryError("Schéma candidat incompatible.")
    if _version_tag(target, "feature_schema_sha256") != _feature_schema_sha256(
        FEATURE_COLUMNS
    ):
        raise RegistryError("Ordre des features candidate incompatible.")
    before = _alias_version(registry_client, registered_model_name, "candidate")
    before_version = str(before.version) if before else None
    if before_version != (
        str(expected_candidate_version)
        if expected_candidate_version is not None
        else None
    ):
        raise RegistryError(
            "L'alias candidate a changé; relire l'état avant de réessayer."
        )
    registry_client.set_model_version_tag(
        registered_model_name,
        str(target.version),
        "approval_status",
        approval_status,
    )
    registry_client.set_model_version_tag(
        registered_model_name,
        str(target.version),
        "approval_actor",
        actor,
    )
    if approval_reference:
        registry_client.set_model_version_tag(
            registered_model_name,
            str(target.version),
            "approval_reference",
            approval_reference.strip(),
        )
    registry_client.set_registered_model_alias(
        registered_model_name, "candidate", str(target.version)
    )
    after = _alias_version(registry_client, registered_model_name, "candidate")
    if after is None or str(after.version) != str(target.version):
        raise RegistryError("L'alias candidate n'a pas été appliqué comme demandé.")
    audit_run_id = _record_governance_event(
        registry_client,
        event={
            "action": "set_candidate",
            "name": registered_model_name,
            "actor": actor,
            "before_version": before_version or "none",
            "after_version": str(target.version),
            "approval_status": approval_status,
            "approval_reference": approval_reference or "none",
        },
    )
    return {
        "name": registered_model_name,
        "alias": "candidate",
        "version": str(target.version),
        "approval_status": approval_status,
        "audit_run_id": audit_run_id,
    }


def promote_to_champion(
    version: int | str,
    *,
    approved_by: str,
    promoted_by: str,
    decision_reference: str,
    expected_champion_version: int | str | None,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    client: MlflowClientProtocol | None = None,
    tracking_uri: str | None = None,
) -> dict[str, Any]:
    """Promote an explicitly approved candidate; never promote by recency."""
    _validate_model_name(registered_model_name)
    approved_by = _nonempty(approved_by, "approved_by")
    promoted_by = _nonempty(promoted_by, "promoted_by")
    decision_reference = _decision_reference(decision_reference, "decision_reference")
    registry_client = client or _client(tracking_uri)
    target = _get_version(registry_client, registered_model_name, version)
    candidate = _alias_version(registry_client, registered_model_name, "candidate")
    if candidate is None or str(candidate.version) != str(target.version):
        raise RegistryError("Seule la version candidate peut être promue.")
    if _version_tag(target, "approval_status") != "approved":
        raise RegistryError("Promotion refusée: approbation explicite requise.")
    if _version_tag(target, "approval_actor") != approved_by:
        raise RegistryError("L'approbateur ne correspond pas au tag d'approbation.")
    if _version_tag(target, "approval_reference") != decision_reference:
        raise RegistryError("La décision fournie ne correspond pas à l'approbation.")
    if (
        registered_model_name.endswith(EXPERIMENTAL_MODEL_SUFFIX)
        or _version_tag(target, "registry_environment") != "governed"
    ):
        raise RegistryError(
            "Un modèle non-production ne peut pas être promu comme champion métier."
        )
    if _version_tag(target, "integrity") != "verified":
        raise RegistryError("Intégrité de la version non vérifiée.")
    if _version_tag(target, "target") != TARGET_COLUMN:
        raise RegistryError("Cible incompatible.")
    if _version_tag(target, "target_unit") != TARGET_UNIT:
        raise RegistryError("Unité de sortie incompatible.")
    if _schema_version(target) != FEATURE_SCHEMA_VERSION:
        raise RegistryError("Schéma incompatible.")
    if _version_tag(target, "feature_schema_sha256") != _feature_schema_sha256(
        FEATURE_COLUMNS
    ):
        raise RegistryError("Ordre des features incompatible.")
    _require_business_approval(target, registered_model_name)
    for metric in ("mae_mm_day", "rmse_mm_day"):
        try:
            value = float(_version_tag(target, metric))
        except ValueError as exc:
            raise RegistryError(f"Métrique validation invalide: {metric}.") from exc
        if not math.isfinite(value) or value < 0:
            raise RegistryError(f"Métrique validation invalide: {metric}.")

    before = _alias_version(registry_client, registered_model_name, "champion")
    before_version = str(before.version) if before else None
    expected = (
        str(expected_champion_version)
        if expected_champion_version is not None
        else None
    )
    if before_version != expected:
        raise RegistryError(
            "L'alias champion ne correspond plus à la version attendue; "
            "aucune promotion effectuée."
        )
    registry_client.set_registered_model_alias(
        registered_model_name, "champion", str(target.version)
    )
    after = _alias_version(registry_client, registered_model_name, "champion")
    if after is None or str(after.version) != str(target.version):
        raise RegistryError("L'alias champion n'a pas été appliqué comme demandé.")
    audit_run_id = _record_governance_event(
        registry_client,
        event={
            "action": "promote_to_champion",
            "name": registered_model_name,
            "actor": promoted_by,
            "approved_by": approved_by,
            "decision_reference": decision_reference,
            "before_version": before_version or "none",
            "after_version": str(target.version),
        },
    )
    return {
        "name": registered_model_name,
        "alias": "champion",
        "version": str(target.version),
        "previous_version": before_version,
        "audit_run_id": audit_run_id,
    }


def _load_sklearn_model(model_uri: str, *, tracking_uri: str | None = None) -> Any:
    try:
        import mlflow
        import mlflow.sklearn
    except ModuleNotFoundError as exc:
        if exc.name == "mlflow" or str(exc.name).startswith("mlflow."):
            raise RegistryError(
                'Installer MLflow complet avec `python -m pip install -e ".[registry]"`.'
            ) from exc
        raise
    try:
        mlflow.set_tracking_uri(_tracking_uri(tracking_uri))
        return mlflow.sklearn.load_model(model_uri)
    except Exception as exc:
        raise RegistryError(
            f"Impossible de charger le modèle {model_uri}: {exc}"
        ) from exc


def _loaded_version(
    model: Any,
    model_name: str,
    version: Any,
    *,
    require_integrity: bool = True,
) -> LoadedChampion:
    tags = dict(version.tags)
    feature_names = FEATURE_COLUMNS
    schema_version = _schema_version(version)
    if (
        tags.get("feature_schema_sha256") != _feature_schema_sha256(FEATURE_COLUMNS)
        or schema_version != FEATURE_SCHEMA_VERSION
        or tags.get("target") != TARGET_COLUMN
        or tags.get("target_unit") != TARGET_UNIT
        or (require_integrity and tags.get("integrity") != "verified")
        or "proxy" not in tags.get("target_status", "").lower()
    ):
        raise RegistryError("Schéma, cible ou unité Registry incompatible.")
    if getattr(model, "n_features_in_", len(feature_names)) != len(feature_names):
        raise RegistryError("Le modèle chargé n'a pas le nombre de features attendu.")
    return LoadedChampion(
        model=model,
        model_name=model_name,
        version=str(version.version),
        source_training_run_id=_version_tag(version, "source_training_run_id"),
        algorithm=_version_tag(version, "algorithm"),
        target=TARGET_COLUMN,
        target_status=_version_tag(version, "target_status"),
        feature_names=feature_names,
    )


def _probe_loaded_model(champion: LoadedChampion) -> float:
    probe_features: dict[str, float | str] = {
        name: ("hiver" if name == "season" else 0.0) for name in champion.feature_names
    }
    from .modeling import _raw_feature_matrix

    try:
        prediction = float(
            champion.model.predict(
                _raw_feature_matrix([probe_features], champion.feature_names)
            )[0]
        )
    except Exception as exc:
        raise RegistryError(
            "Le modèle Registry a échoué au test de chargement."
        ) from exc
    if not math.isfinite(prediction):
        raise RegistryError("Le modèle Registry retourne une valeur non finie.")
    return max(0.0, prediction)


def load_champion(
    *,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    client: MlflowClientProtocol | None = None,
    tracking_uri: str | None = None,
) -> LoadedChampion:
    _validate_model_name(registered_model_name)
    registry_client = client or _client(tracking_uri)
    champion = _alias_version(registry_client, registered_model_name, "champion")
    if champion is None:
        raise RegistryError(
            "Aucun alias champion n'existe; aucun modèle par défaut ne sera choisi."
        )
    _require_business_approval(champion, registered_model_name)
    _ready_version(
        registry_client,
        registered_model_name,
        champion,
        timeout_seconds=0,
    )
    model_uri = f"models:/{registered_model_name}@champion"
    model = _load_sklearn_model(model_uri, tracking_uri=tracking_uri)
    return _loaded_version(model, registered_model_name, champion)


def predict_champion(
    input_path: Path,
    target_date: date,
    *,
    area_m2: float = 10_000,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    client: MlflowClientProtocol | None = None,
    tracking_uri: str | None = None,
) -> dict[str, Any]:
    if not math.isfinite(area_m2) or area_m2 <= 0:
        raise RegistryError("La surface doit être finie et strictement positive.")
    from .modeling import _raw_feature_matrix
    from .temporal_preprocessing import load_weather_dataset

    champion = load_champion(
        registered_model_name=registered_model_name,
        client=client,
        tracking_uri=tracking_uri,
    )
    weather_rows = load_weather_dataset(input_path)
    issue_date = target_date - timedelta(days=1)
    if not any(row["date"] == issue_date for row in weather_rows):
        raise RegistryError(f"La météo du jour d'émission {issue_date} est absente.")
    feature_row = next(
        iter(
            build_weather_features(
                weather_rows,
                [issue_date],
                weather_source=input_path.stem,
                availability_delay_days=0,
            )
        )
    )
    feature_values = {name: feature_row[name] for name in champion.feature_names}
    try:
        raw_prediction = float(
            champion.model.predict(
                _raw_feature_matrix([feature_values], champion.feature_names)
            )[0]
        )
    except Exception as exc:
        raise RegistryError("L'inférence J+1 du champion a échoué.") from exc
    if not math.isfinite(raw_prediction):
        raise RegistryError("Le champion a retourné une prédiction non finie.")
    prediction = max(0.0, raw_prediction)
    return {
        "date": target_date.isoformat(),
        "model": champion.algorithm,
        "registered_model": champion.model_name,
        "version": champion.version,
        "source_training_run_id": champion.source_training_run_id,
        "target": champion.target,
        "target_status": champion.target_status,
        "prediction_mm_day": prediction,
        "prediction_l_day": prediction * area_m2,
        "area_m2": area_m2,
        "features": feature_values,
        "issue_date": feature_row["issue_date"].isoformat(),
        "weather_cutoff_date": feature_row["weather_cutoff_date"].isoformat(),
        "horizon_days": feature_row["horizon_days"],
        "features_use_only_weather_before_target_date": True,
    }


def rollback_champion(
    version: int | str,
    *,
    actor: str,
    expected_current_version: int | str,
    registered_model_name: str = REGISTERED_MODEL_NAME,
    client: MlflowClientProtocol | None = None,
    tracking_uri: str | None = None,
) -> dict[str, Any]:
    """Move champion to an older READY version after loading and probing it."""
    _validate_model_name(registered_model_name)
    actor = _nonempty(actor, "actor")
    registry_client = client or _client(tracking_uri)
    target = _get_version(registry_client, registered_model_name, version)
    current = _alias_version(registry_client, registered_model_name, "champion")
    if current is None:
        raise RegistryError("Rollback impossible: aucun alias champion n'existe.")
    if str(current.version) != str(expected_current_version):
        raise RegistryError(
            "L'alias champion a changé; relire l'état avant de faire le rollback."
        )
    if int(target.version) >= int(current.version):
        raise RegistryError("Le rollback doit viser une version antérieure.")
    if _version_tag(target, "integrity") != "verified":
        raise RegistryError("La version cible n'a pas une intégrité vérifiée.")
    _require_business_approval(target, registered_model_name)
    source_run_id = _version_tag(target, "source_training_run_id")
    if not _version_tag(target, "dataset_sha256"):
        raise RegistryError("La provenance dataset de la cible est absente.")
    model = _load_sklearn_model(
        f"models:/{registered_model_name}/{target.version}",
        tracking_uri=tracking_uri,
    )
    loaded = _loaded_version(model, registered_model_name, target)
    probe_prediction = _probe_loaded_model(loaded)
    registry_client.set_registered_model_alias(
        registered_model_name, "champion", str(target.version)
    )
    after = _alias_version(registry_client, registered_model_name, "champion")
    if after is None or str(after.version) != str(target.version):
        raise RegistryError("L'alias champion n'a pas été restauré comme demandé.")
    audit_run_id = _record_governance_event(
        registry_client,
        event={
            "action": "rollback_champion",
            "name": registered_model_name,
            "actor": actor,
            "before_version": str(current.version),
            "after_version": str(target.version),
            "source_training_run_id": source_run_id,
            "probe_prediction_mm_day": format(probe_prediction, ".17g"),
        },
    )
    return {
        "name": registered_model_name,
        "alias": "champion",
        "previous_version": str(current.version),
        "version": str(target.version),
        "source_training_run_id": source_run_id,
        "probe_prediction_mm_day": probe_prediction,
        "audit_run_id": audit_run_id,
    }


def _date_argument(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Date attendue au format AAAA-MM-JJ.") from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tracking-uri",
        default=os.environ.get("MLFLOW_TRACKING_URI", DEFAULT_TRACKING_URI),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    versions_parser = commands.add_parser("versions")
    versions_parser.add_argument("--name", default=REGISTERED_MODEL_NAME)
    inspect_parser = commands.add_parser("inspect")
    inspect_parser.add_argument("version")
    inspect_parser.add_argument("--name", default=REGISTERED_MODEL_NAME)
    register_parser = commands.add_parser("register")
    register_parser.add_argument("--run-id", required=True)
    register_parser.add_argument("--name", default=REGISTERED_MODEL_NAME)
    register_parser.add_argument(
        "--environment", choices=("governed", "non-production")
    )
    candidate_parser = commands.add_parser("candidate")
    candidate_parser.add_argument("version")
    candidate_parser.add_argument("--name", default=REGISTERED_MODEL_NAME)
    candidate_parser.add_argument("--by", required=True)
    candidate_parser.add_argument(
        "--approval-status", choices=("pending", "approved"), default="pending"
    )
    candidate_parser.add_argument("--approval-reference")
    candidate_parser.add_argument("--expected-candidate-version", type=int)
    promote_parser = commands.add_parser("promote")
    promote_parser.add_argument("version")
    promote_parser.add_argument("--name", default=REGISTERED_MODEL_NAME)
    promote_parser.add_argument("--approved-by", required=True)
    promote_parser.add_argument("--by", required=True)
    promote_parser.add_argument("--decision-reference", required=True)
    promote_parser.add_argument("--expected-champion-version", type=int)
    rollback_parser = commands.add_parser("rollback")
    rollback_parser.add_argument("version")
    rollback_parser.add_argument("--name", default=REGISTERED_MODEL_NAME)
    rollback_parser.add_argument("--by", required=True)
    rollback_parser.add_argument("--expected-current-version", required=True)
    predict_parser = commands.add_parser("predict")
    predict_parser.add_argument("--name", default=REGISTERED_MODEL_NAME)
    predict_parser.add_argument("--input", type=Path, required=True)
    predict_parser.add_argument("--date", type=_date_argument, required=True)
    predict_parser.add_argument("--area-m2", type=float, default=10_000)
    args = parser.parse_args(argv)
    try:
        client = _client(args.tracking_uri)
        if args.command == "versions":
            result = list_versions(
                registered_model_name=args.name,
                client=client,
                tracking_uri=args.tracking_uri,
            )
        elif args.command == "inspect":
            result = inspect_version(
                args.version,
                registered_model_name=args.name,
                client=client,
                tracking_uri=args.tracking_uri,
            )
        elif args.command == "register":
            result = register_trained_run(
                args.run_id,
                registered_model_name=args.name,
                tracking_uri=args.tracking_uri,
                client=client,
                registry_environment=args.environment,
            )
        elif args.command == "candidate":
            result = set_candidate(
                args.version,
                actor=args.by,
                approval_status=args.approval_status,
                approval_reference=args.approval_reference,
                registered_model_name=args.name,
                expected_candidate_version=args.expected_candidate_version,
                client=client,
                tracking_uri=args.tracking_uri,
            )
        elif args.command == "promote":
            result = promote_to_champion(
                args.version,
                approved_by=args.approved_by,
                promoted_by=args.by,
                decision_reference=args.decision_reference,
                expected_champion_version=args.expected_champion_version,
                registered_model_name=args.name,
                client=client,
                tracking_uri=args.tracking_uri,
            )
        elif args.command == "rollback":
            result = rollback_champion(
                args.version,
                actor=args.by,
                expected_current_version=args.expected_current_version,
                registered_model_name=args.name,
                client=client,
                tracking_uri=args.tracking_uri,
            )
        else:
            result = predict_champion(
                args.input,
                args.date,
                area_m2=args.area_m2,
                registered_model_name=args.name,
                client=client,
                tracking_uri=args.tracking_uri,
            )
    except RegistryError as exc:
        print(f"Erreur Registry MLflow : {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
