"""Vérification locale du tracking MLflow avec des valeurs de démonstration."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Mapping, Protocol, Sequence


EXPERIMENT_NAME = "Irrigation-Edge-AI"
DEFAULT_TRACKING_URI = "http://127.0.0.1:5001"
RUN_TAGS = {
    "jira_issue": "TMGROUP-21",
    "purpose": "infrastructure-smoke-test",
}
DEMO_PARAMS = {
    "demo_dataset": "synthetic-demo-only",
    "demo_iterations": "3",
}
DEMO_METRIC = {"demo_score": 0.75}
ARTIFACT_NAME = "smoke-test.json"
DEMO_ARTIFACT = {
    "data_kind": "demonstration",
    "purpose": "TMGROUP-21 infrastructure smoke test; synthetic demonstration data only",
    "values": {"demo_score": 0.75, "demo_samples": 3},
}


class _RunInfo(Protocol):
    status: str
    run_id: str


class _RunData(Protocol):
    params: Mapping[str, str]
    metrics: Mapping[str, float]
    tags: Mapping[str, str]


class _Run(Protocol):
    info: _RunInfo
    data: _RunData


class _Experiment(Protocol):
    experiment_id: str


class _MlflowReader(Protocol):
    def get_run(self, run_id: str) -> _Run: ...

    def download_artifacts(
        self, run_id: str, artifact_path: str, dst_path: str
    ) -> str: ...


class _MlflowClient(_MlflowReader, Protocol):
    def get_experiment_by_name(self, name: str) -> _Experiment | None: ...

    def create_experiment(self, name: str) -> str: ...

    def create_run(self, experiment_id: str, *, tags: dict[str, str]) -> _Run: ...

    def log_param(self, run_id: str, key: str, value: str) -> None: ...

    def log_metric(self, run_id: str, key: str, value: float) -> None: ...

    def log_artifact(self, run_id: str, local_path: str) -> None: ...

    def set_terminated(self, run_id: str, status: str) -> None: ...


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tracking-uri",
        default=os.environ.get("MLFLOW_TRACKING_URI", DEFAULT_TRACKING_URI),
        help="URI du serveur MLflow (ou variable MLFLOW_TRACKING_URI)",
    )
    parser.add_argument(
        "--verify-run-id",
        help="vérifier un run existant au lieu d’en créer un",
    )
    args = parser.parse_args(argv)
    if not args.tracking_uri.strip():
        parser.error("--tracking-uri ne peut pas être vide")
    return args


def verify_run(client: _MlflowReader, run_id: str) -> None:
    run = client.get_run(run_id)
    if run.info.status != "FINISHED":
        raise RuntimeError(f"Le run {run_id} n’est pas terminé : {run.info.status}")

    for key, value in DEMO_PARAMS.items():
        if run.data.params.get(key) != value:
            raise RuntimeError(f"Paramètre absent ou incorrect : {key}")
    for key, value in RUN_TAGS.items():
        if run.data.tags.get(key) != value:
            raise RuntimeError(f"Tag absent ou incorrect : {key}")
    for key, value in DEMO_METRIC.items():
        if run.data.metrics.get(key) != value:
            raise RuntimeError(f"Métrique absente ou incorrecte : {key}")

    with tempfile.TemporaryDirectory(prefix="mlflow-smoke-") as download_dir:
        artifact_path = client.download_artifacts(
            run_id, ARTIFACT_NAME, dst_path=download_dir
        )
        artifact = json.loads(
            Path(artifact_path).read_text(encoding="utf-8")
        )
    if artifact != DEMO_ARTIFACT:
        raise RuntimeError(f"Contenu d’artefact inattendu pour le run {run_id}")


def create_smoke_run(client: _MlflowClient) -> str:
    experiment = client.get_experiment_by_name(EXPERIMENT_NAME)
    experiment_id = (
        experiment.experiment_id
        if experiment is not None
        else client.create_experiment(EXPERIMENT_NAME)
    )
    run = client.create_run(experiment_id, tags=RUN_TAGS)
    run_id = run.info.run_id
    status = "FAILED"
    try:
        for key, value in DEMO_PARAMS.items():
            client.log_param(run_id, key, value)
        for key, value in DEMO_METRIC.items():
            client.log_metric(run_id, key, value)

        with tempfile.TemporaryDirectory(prefix="mlflow-smoke-") as artifact_dir:
            artifact_path = Path(artifact_dir, ARTIFACT_NAME)
            artifact_path.write_text(
                json.dumps(DEMO_ARTIFACT, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            client.log_artifact(run_id, str(artifact_path))
        status = "FINISHED"
    finally:
        client.set_terminated(run_id, status=status)

    return run_id


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        from mlflow import MlflowClient
    except ModuleNotFoundError:
        print(
            'MLflow est requis : installez le client avec '
            '`python -m pip install -e ".[mlflow]"`.',
            file=sys.stderr,
        )
        return 2

    client = MlflowClient(tracking_uri=args.tracking_uri)
    run_id = args.verify_run_id or create_smoke_run(client)
    verify_run(client, run_id)
    print(f"tracking_uri={args.tracking_uri}")
    print(f"experiment_name={EXPERIMENT_NAME}")
    print(f"run_id={run_id}")
    print("verification=passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
