"""Network-free tests for Registry validation and governed alias changes."""

from __future__ import annotations

import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from irrigation_edge_ai import model_registry
from irrigation_edge_ai.temporal_preprocessing import (
    FEATURE_SCHEMA_VERSION,
    TARGET_COLUMN,
)
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS


DATASET_SHA256 = "a" * 64
GIT_COMMIT = "b" * 40


class FakeMlflowError(Exception):
    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.json = {"message": message}


def _training_metadata(seed: int = 42) -> dict[str, object]:
    schema = [
        {
            "name": name,
            "type": "category" if name == "season" else "number",
            "unit": "category" if name == "season" else "unitless",
        }
        for name in FEATURE_COLUMNS
    ]
    return {
        "seed": seed,
        "git_commit": GIT_COMMIT,
        "git_dirty": False,
        "target": TARGET_COLUMN,
        "target_status": "agronomic proxy; not measured field irrigation",
        "proxy": {"unit": "mm/jour"},
        "input": {"sha256": DATASET_SHA256},
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_schema": schema,
        "selected_model": "random_forest",
        "validation_metrics": {
            "random_forest": {"mae_mm_day": 0.18, "rmse_mm_day": 0.24}
        },
    }


class FakeModel:
    n_features_in_ = len(FEATURE_COLUMNS)

    def predict(self, features):
        return [0.2 for _ in features]


class FakeRegistryClient:
    def __init__(self) -> None:
        self.runs: dict[str, object] = {}
        self.versions: dict[str, SimpleNamespace] = {}
        self.aliases: dict[tuple[str, str], str] = {}
        self.audit_runs: list[dict[str, object]] = []
        self.model_names: set[str] = set()
        self.fail_get_run: Exception | None = None

    def add_run(self, run_id: str, seed: int = 42) -> None:
        self.runs[run_id] = SimpleNamespace(
            info=SimpleNamespace(status="FINISHED"),
            data=SimpleNamespace(
                tags={
                    "run_type": "real-model-training",
                    "model_name": "random_forest",
                },
                params={
                    "algorithm": "random_forest",
                    "dataset_sha256": DATASET_SHA256,
                    "seed": str(seed),
                    "git_commit": GIT_COMMIT,
                    "git_dirty": "False",
                },
                metrics={"mae_mm_day": 0.18, "rmse_mm_day": 0.24},
            ),
        )

    def get_run(self, run_id):
        if self.fail_get_run is not None:
            raise self.fail_get_run
        return self.runs[run_id]

    def download_artifacts(self, run_id, path, dst_path):
        raise FileNotFoundError(path)

    def create_registered_model(self, name, tags=None):
        if name in self.model_names:
            raise FakeMlflowError("model exists", error_code="RESOURCE_ALREADY_EXISTS")
        self.model_names.add(name)
        return SimpleNamespace(name=name, tags=tags or {})

    def get_registered_model(self, name):
        if name not in self.model_names:
            raise FakeMlflowError("model absent", error_code="RESOURCE_DOES_NOT_EXIST")
        return SimpleNamespace(
            name=name,
            tags={
                "registry_environment": (
                    "non-production"
                    if name.endswith(model_registry.EXPERIMENTAL_MODEL_SUFFIX)
                    else "governed"
                )
            },
        )

    def create_model_version(
        self, name, source, run_id=None, tags=None, model_id=None
    ):
        number = str(
            1 + sum(version.name == name for version in self.versions.values())
        )
        version = SimpleNamespace(
            name=name,
            version=number,
            source=source,
            run_id=run_id,
            status="READY",
            status_message=None,
            creation_timestamp=123,
            tags=dict(tags or {}),
            model_id=model_id,
        )
        self.versions[(name, number)] = version
        return version

    def get_model_version(self, name, version):
        try:
            return self.versions[(name, str(version))]
        except KeyError as exc:
            raise ValueError("version absent") from exc

    def get_model_version_by_alias(self, name, alias):
        try:
            return self.get_model_version(name, self.aliases[(name, alias)])
        except KeyError as exc:
            raise FakeMlflowError(
                "alias absent", error_code="RESOURCE_DOES_NOT_EXIST"
            ) from exc

    def set_registered_model_alias(self, name, alias, version):
        self.aliases[(name, alias)] = str(version)

    def set_model_version_tag(self, name, version, key, value):
        self.get_model_version(name, version).tags[key] = value

    def search_model_versions(self, filter_string):
        name = filter_string.split("'")[1]
        return [version for version in self.versions.values() if version.name == name]

    def get_experiment_by_name(self, name):
        return None

    def create_experiment(self, name):
        return "governance-experiment"

    def create_run(self, experiment_id, tags):
        run_id = f"audit-{len(self.audit_runs) + 1}"
        self.audit_runs.append({"run_id": run_id, "tags": dict(tags), "params": {}})
        return SimpleNamespace(info=SimpleNamespace(run_id=run_id))

    def log_param(self, run_id, key, value):
        next(run for run in self.audit_runs if run["run_id"] == run_id)["params"][
            key
        ] = value

    def set_terminated(self, run_id, status):
        next(run for run in self.audit_runs if run["run_id"] == run_id)["status"] = (
            status
        )


def _source_artifact(seed: int = 42) -> tuple[dict[str, object], dict[str, object]]:
    metadata = _training_metadata(seed)
    artifact = {
        "model": FakeModel(),
        "model_name": "random_forest",
        "feature_names": list(FEATURE_COLUMNS),
        "input_schema": metadata["feature_schema"],
        "schema_version": FEATURE_SCHEMA_VERSION,
        "target": TARGET_COLUMN,
        "target_status": metadata["target_status"],
        "seed": seed,
        "source_sha256": DATASET_SHA256,
    }
    return artifact, metadata


def _register(
    client: FakeRegistryClient,
    run_id: str,
    seed: int = 42,
    registered_model_name: str = "irrigation-j1-proxy-test-experimental",
):
    client.add_run(run_id, seed)
    artifact, metadata = _source_artifact(seed)
    with (
        patch.object(
            model_registry, "_source_artifacts", return_value=(artifact, metadata)
        ),
        patch.object(
            model_registry,
            "_log_registry_model",
            return_value=(
                f"package-{run_id}",
                f"models:/m-{run_id}",
                f"m-{run_id}",
            ),
        ),
        patch.object(model_registry, "_load_sklearn_model", return_value=FakeModel()),
    ):
        return model_registry.register_trained_run(
            run_id,
            registered_model_name=registered_model_name,
            client=client,
        )


class ModelRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = FakeRegistryClient()
        self.name = "irrigation-j1-proxy-test-experimental"

    def test_registers_two_versions_with_distinct_training_run_ids(self) -> None:
        first = _register(self.client, "training-42", 42)
        second = _register(self.client, "training-43", 43)

        self.assertEqual((first["version"], second["version"]), ("1", "2"))
        self.assertEqual(first["source_training_run_id"], "training-42")
        self.assertEqual(second["source_training_run_id"], "training-43")
        self.assertEqual(first["tags"]["dataset_sha256"], DATASET_SHA256)
        self.assertEqual(second["tags"]["seed"], "43")
        self.assertNotIn("feature_names_json", first["tags"])
        self.assertEqual(
            len(first["tags"]["feature_schema_sha256"]),
            64,
        )
        self.assertEqual(first["source"], "models:/m-training-42")
        self.assertEqual(
            self.client.versions[(self.name, "1")].model_id,
            "m-training-42",
        )

    def test_log_model_keeps_skops_and_returns_mlflow_model_identity(self) -> None:
        import mlflow
        import mlflow.sklearn

        model_info = SimpleNamespace(
            model_uri="models:/m-returned-by-mlflow",
            artifact_path=(
                "mlflow-artifacts:/0/models/m-returned-by-mlflow/artifacts"
            ),
            model_id="m-returned-by-mlflow",
        )
        run_context = MagicMock()
        run_context.__enter__.return_value = SimpleNamespace(
            info=SimpleNamespace(run_id="packaging-run")
        )
        provenance = {
            "feature_names_json": json.dumps(list(FEATURE_COLUMNS)),
            "source_training_run_id": "training-run",
            "dataset_sha256": DATASET_SHA256,
            "algorithm": "random_forest",
            "seed": "42",
            "git_commit": GIT_COMMIT,
        }

        with (
            patch.object(mlflow, "set_tracking_uri"),
            patch.object(mlflow, "start_run", return_value=run_context),
            patch.object(
                mlflow.sklearn,
                "log_model",
                return_value=model_info,
            ) as log_model,
        ):
            result = model_registry._log_registry_model(
                FakeModel(),
                tracking_uri="http://tracking.test:5001",
                registered_model_name=f"{self.name}-experimental",
                provenance=provenance,
            )

        self.assertEqual(
            result,
            (
                "packaging-run",
                "models:/m-returned-by-mlflow",
                "m-returned-by-mlflow",
            ),
        )
        self.assertEqual(
            log_model.call_args.kwargs["serialization_format"],
            "skops",
        )
        self.assertEqual(
            log_model.call_args.kwargs["skops_trusted_types"],
            ["numpy.dtype", "sklearn.tree._tree.Tree"],
        )
        self.assertIn("skops", log_model.call_args.kwargs["pip_requirements"])

    def test_candidate_requires_actual_version_and_promotion_approval(self) -> None:
        registered = _register(self.client, "training-42")
        candidate = model_registry.set_candidate(
            registered["version"],
            actor="reviewer",
            registered_model_name=self.name,
            client=self.client,
        )
        self.assertEqual(candidate["alias"], "candidate")
        self.assertEqual(candidate["approval_status"], "pending")
        with self.assertRaisesRegex(model_registry.RegistryError, "approbation"):
            model_registry.promote_to_champion(
                registered["version"],
                approved_by="reviewer",
                promoted_by="operator",
                decision_reference="TMGROUP-20: approved",
                expected_champion_version=None,
                registered_model_name=self.name,
                client=self.client,
            )

    def test_approval_reference_must_identify_tmg20(self) -> None:
        registered = _register(self.client, "training-42")
        with self.assertRaisesRegex(model_registry.RegistryError, "TMGROUP-20"):
            model_registry.set_candidate(
                registered["version"],
                actor="reviewer",
                approval_status="approved",
                approval_reference="some-other-ticket",
                registered_model_name=self.name,
                client=self.client,
            )

    def test_promotes_only_approved_candidate_and_audits_actor_and_versions(
        self,
    ) -> None:
        governed_name = "irrigation-j1-proxy-governed-test"
        registered = _register(
            self.client,
            "training-42",
            registered_model_name=governed_name,
        )
        model_registry.set_candidate(
            registered["version"],
            actor="reviewer",
            approval_status="approved",
            approval_reference="TMGROUP-20: decision-123",
            registered_model_name=governed_name,
            client=self.client,
        )
        result = model_registry.promote_to_champion(
            registered["version"],
            approved_by="reviewer",
            promoted_by="operator",
            decision_reference="TMGROUP-20: decision-123",
            expected_champion_version=None,
            registered_model_name=governed_name,
            client=self.client,
        )

        self.assertEqual(result["version"], "1")
        self.assertEqual(result["previous_version"], None)
        self.assertEqual(self.client.aliases[(governed_name, "champion")], "1")
        audit = self.client.audit_runs[-1]
        self.assertEqual(audit["tags"]["actor"], "operator")
        self.assertEqual(audit["params"]["before_version"], "none")
        self.assertEqual(audit["params"]["after_version"], "1")

    def test_rollback_loads_and_probes_older_version_before_alias_change(self) -> None:
        first = _register(self.client, "training-42", 42)
        second = _register(self.client, "training-43", 43)
        self.client.set_registered_model_alias(self.name, "champion", second["version"])
        with patch.object(
            model_registry, "_load_sklearn_model", return_value=FakeModel()
        ):
            result = model_registry.rollback_champion(
                first["version"],
                actor="operator",
                expected_current_version=second["version"],
                registered_model_name=self.name,
                client=self.client,
            )

        self.assertEqual(result["version"], "1")
        self.assertEqual(result["previous_version"], "2")
        self.assertAlmostEqual(result["probe_prediction_mm_day"], 0.2)
        self.assertEqual(self.client.aliases[(self.name, "champion")], "1")
        self.assertEqual(self.client.audit_runs[-1]["params"]["before_version"], "2")

    def test_stale_alias_and_invalid_version_fail_without_changing_alias(self) -> None:
        registered = _register(self.client, "training-42")
        self.client.set_registered_model_alias(self.name, "candidate", "1")
        with self.assertRaisesRegex(model_registry.RegistryError, "a changé"):
            model_registry.set_candidate(
                registered["version"],
                actor="reviewer",
                registered_model_name=self.name,
                expected_candidate_version=None,
                client=self.client,
            )
        with self.assertRaisesRegex(model_registry.RegistryError, "inexistante"):
            model_registry.inspect_version(
                999, registered_model_name=self.name, client=self.client
            )
        self.assertEqual(self.client.aliases[(self.name, "candidate")], "1")

    def test_missing_artifact_and_incompatible_schema_are_rejected(self) -> None:
        self.client.add_run("training-42")
        with patch.object(
            model_registry,
            "_source_artifacts",
            side_effect=model_registry.RegistryError("artefact absent"),
        ):
            with self.assertRaisesRegex(model_registry.RegistryError, "absent"):
                model_registry.register_trained_run(
                    "training-42",
                    registered_model_name=self.name,
                    client=self.client,
                )

        artifact, metadata = _source_artifact()
        metadata["feature_schema_version"] = 999
        with (
            patch.object(
                model_registry,
                "_source_artifacts",
                return_value=(artifact, metadata),
            ),
            self.assertRaisesRegex(model_registry.RegistryError, "Schéma"),
        ):
            model_registry.register_trained_run(
                "training-42",
                registered_model_name=self.name,
                client=self.client,
            )

    def test_missing_alias_response_from_mlflow_3_is_treated_as_unset(self) -> None:
        self.client.get_model_version_by_alias = MagicMock(
            side_effect=FakeMlflowError(
                "Registered model alias candidate not found.",
                error_code="INVALID_PARAMETER_VALUE",
            )
        )
        self.assertIsNone(
            model_registry._alias_version(self.client, self.name, "candidate")
        )

        self.client.get_model_version_by_alias.side_effect = FakeMlflowError(
            "Alias lookup rejected for another reason.",
            error_code="INVALID_PARAMETER_VALUE",
        )
        with self.assertRaisesRegex(model_registry.RegistryError, "Impossible"):
            model_registry._alias_version(self.client, self.name, "candidate")

    def test_training_run_must_be_finished_and_versions_are_inspectable(self) -> None:
        registered = _register(self.client, "training-42")
        run = self.client.runs["training-42"]
        run.info.status = "RUNNING"
        with self.assertRaisesRegex(model_registry.RegistryError, "FINISHED"):
            model_registry.register_trained_run(
                "training-42",
                registered_model_name=self.name,
                client=self.client,
            )

        inspected = model_registry.inspect_version(
            registered["version"],
            registered_model_name=self.name,
            client=self.client,
        )
        self.assertEqual(inspected["source_training_run_id"], "training-42")
        self.assertEqual(inspected["feature_names"], list(FEATURE_COLUMNS))
        self.assertEqual(
            model_registry.list_versions(
                registered_model_name=self.name, client=self.client
            ),
            [inspected],
        )

    def test_missing_champion_fails_without_latest_fallback(self) -> None:
        _register(self.client, "training-42")
        with self.assertRaisesRegex(
            model_registry.RegistryError, "Aucun alias champion"
        ):
            model_registry.load_champion(
                registered_model_name=self.name,
                client=self.client,
            )

    def test_champion_load_resolves_mlflow_alias_and_checks_schema(self) -> None:
        registered = _register(self.client, "training-42")
        self.client.set_registered_model_alias(
            self.name, "champion", registered["version"]
        )
        with patch.object(
            model_registry, "_load_sklearn_model", return_value=FakeModel()
        ) as load_model:
            loaded = model_registry.load_champion(
                registered_model_name=self.name,
                client=self.client,
            )

        self.assertEqual(loaded.version, "1")
        self.assertEqual(loaded.feature_names, FEATURE_COLUMNS)
        load_model.assert_called_once_with(
            f"models:/{self.name}@champion",
            tracking_uri=None,
        )

    def test_mlflow_api_error_is_reported_as_registry_error(self) -> None:
        self.client.fail_get_run = ConnectionError("tracking server unavailable")
        with self.assertRaisesRegex(model_registry.RegistryError, "run MLflow"):
            model_registry.register_trained_run(
                "training-unavailable",
                registered_model_name=self.name,
                client=self.client,
            )


if __name__ == "__main__":
    unittest.main()
