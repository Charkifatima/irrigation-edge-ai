"""Opt-in real MLflow Registry exercise with two independently trained models."""

from __future__ import annotations

from datetime import date
import hashlib
import json
import os
import socket
import sys
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from irrigation_edge_ai import model_registry
from irrigation_edge_ai.experiment_tracking import DEFAULT_TRACKING_URI
from irrigation_edge_ai.modeling import DEFAULT_INPUT, train


@unittest.skipUnless(
    os.environ.get("RUN_MLFLOW_REGISTRY_INTEGRATION") == "1",
    "définir RUN_MLFLOW_REGISTRY_INTEGRATION=1 avec serveur MLflow et dépendances registry",
)
class ModelRegistryIntegrationTests(unittest.TestCase):
    def test_two_real_versions_candidate_inference_and_demo_rollback(self) -> None:
        import mlflow
        from fastapi.testclient import TestClient
        from mlflow.artifacts import download_artifacts
        from mlflow.tracking import MlflowClient

        from irrigation_edge_ai import edge_model
        from irrigation_edge_ai.edge_api import create_app

        dataset_sha256 = hashlib.sha256(DEFAULT_INPUT.read_bytes()).hexdigest()
        tracking_uri = os.environ.get("MLFLOW_TRACKING_URI", DEFAULT_TRACKING_URI)
        mlflow.set_tracking_uri(tracking_uri)
        client = MlflowClient(tracking_uri=tracking_uri)
        suffix = uuid.uuid4().hex[:8]
        registered_model_name = f"irrigation-j1-proxy-{suffix}-experimental"

        with tempfile.TemporaryDirectory(prefix="tmg42-registry-") as directory:
            root = Path(directory)
            runs = []
            registrations = []
            for seed in (42, 43):
                output_dir = root / f"models-seed-{seed}"
                preprocessing_dir = root / f"preprocessing-seed-{seed}"
                result = train(
                    DEFAULT_INPUT,
                    output_dir,
                    seed=seed,
                    tracking_uri=tracking_uri,
                    preprocessing_dir=preprocessing_dir,
                )
                selected_run = result["mlflow"]["runs"][result["selected_model"]]
                run_id = selected_run["run_id"]
                self.assertIsNotNone(run_id)
                self.assertEqual(
                    client.get_run(run_id).info.status,
                    "FINISHED",
                )
                runs.append((seed, run_id, result["selected_model"]))
                registrations.append(
                    model_registry.register_trained_run(
                        run_id,
                        registered_model_name=registered_model_name,
                        tracking_uri=tracking_uri,
                        client=client,
                    )
                )

            self.assertNotEqual(runs[0][1], runs[1][1])
            self.assertEqual(
                [item["source_training_run_id"] for item in registrations],
                [item[1] for item in runs],
            )
            versions = model_registry.list_versions(
                registered_model_name=registered_model_name,
                tracking_uri=tracking_uri,
                client=client,
            )
            self.assertEqual(len(versions), 2)
            self.assertEqual(
                [item["seed"] for item in versions],
                ["42", "43"],
            )
            for registration, (seed, run_id, _) in zip(
                registrations, runs, strict=True
            ):
                version = client.get_model_version(
                    registered_model_name, registration["version"]
                )
                self.assertEqual(version.status, "READY")
                self.assertEqual(version.tags["seed"], str(seed))
                self.assertEqual(version.tags["source_training_run_id"], run_id)
                self.assertEqual(version.tags["integrity"], "verified")
                self.assertEqual(version.tags["dataset_sha256"], dataset_sha256)
                artifact_dir = download_artifacts(
                    artifact_uri=registration["source"],
                    dst_path=str(
                        root / f"registry-version-{registration['version']}"
                    ),
                    tracking_uri=tracking_uri,
                )
                self.assertTrue((Path(artifact_dir) / "MLmodel").is_file())
                self.assertTrue((Path(artifact_dir) / "model.skops").is_file())

            candidate_version = registrations[1]["version"]
            model_registry.set_candidate(
                candidate_version,
                actor="integration-test",
                registered_model_name=registered_model_name,
                client=client,
                tracking_uri=tracking_uri,
            )
            self.assertEqual(
                str(
                    client.get_model_version_by_alias(
                        registered_model_name, "candidate"
                    ).version
                ),
                candidate_version,
            )
            # Direct alias assignment is confined to this randomly named,
            # explicitly non-production model to exercise rollback mechanics.
            self.assertTrue(registered_model_name.endswith("-experimental"))
            candidate = client.get_model_version_by_alias(
                registered_model_name, "candidate"
            )
            self.assertEqual(candidate.status, "READY")
            self.assertEqual(candidate.tags["integrity"], "verified")
            with self.assertRaisesRegex(model_registry.RegistryError, "approbation"):
                model_registry.promote_to_champion(
                    candidate_version,
                    approved_by="integration-test",
                    promoted_by="integration-test",
                    decision_reference="TMGROUP-20: simulation expérimentale",
                    expected_champion_version=None,
                    registered_model_name=registered_model_name,
                    client=client,
                    tracking_uri=tracking_uri,
                )
            client.set_registered_model_alias(
                registered_model_name,
                "champion",
                candidate_version,
            )
            before = model_registry.predict_champion(
                DEFAULT_INPUT,
                date(2024, 6, 5),
                registered_model_name=registered_model_name,
                client=client,
                tracking_uri=tracking_uri,
            )
            self.assertGreaterEqual(before["prediction_mm_day"], 0)
            self.assertAlmostEqual(
                before["prediction_l_day"],
                before["prediction_mm_day"] * 10_000,
            )

            def verify_edge(expected, phase):
                probes = root / f"probes-{phase}.json"
                probes.write_text(json.dumps([expected["features"]]), encoding="utf-8")
                artifact = root / f"edge-{phase}.joblib"
                with (
                    patch.dict(os.environ, {"MLFLOW_TRACKING_URI": tracking_uri}),
                    patch.object(sys, "argv", [
                        "edge_model", "--registry-model", registered_model_name,
                        "--probes", str(probes), "--output", str(artifact),
                    ]),
                ):
                    edge_model.main()
                with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
                    app = create_app(artifact)
                with (
                    TestClient(app) as edge,
                    patch.object(socket.socket, "connect", side_effect=AssertionError("network")),
                ):
                    health = edge.get("/health")
                    self.assertEqual(health.status_code, 200)
                    self.assertEqual(health.json()["model_version"], expected["version"])
                    response = edge.post("/predict", json=expected["features"])
                    self.assertEqual(response.status_code, 200)
                    prediction = response.json()
                self.assertEqual(prediction["model_version"], expected["version"])
                self.assertEqual(prediction["source_training_run_id"], expected["source_training_run_id"])
                self.assertAlmostEqual(
                    prediction["prediction_mm_day"], expected["prediction_mm_day"], places=10
                )
                print(f"edge_{phase}={prediction!r}")

            verify_edge(before, "before_rollback")
            rollback = model_registry.rollback_champion(
                registrations[0]["version"],
                actor="integration-test",
                expected_current_version=candidate_version,
                registered_model_name=registered_model_name,
                client=client,
                tracking_uri=tracking_uri,
            )
            self.assertEqual(rollback["version"], registrations[0]["version"])
            self.assertTrue(rollback["audit_run_id"])
            self.assertEqual(
                str(
                    client.get_model_version_by_alias(
                        registered_model_name, "candidate"
                    ).version
                ),
                candidate_version,
            )
            self.assertEqual(
                str(
                    client.get_model_version_by_alias(
                        registered_model_name, "champion"
                    ).version
                ),
                registrations[0]["version"],
            )
            after = model_registry.predict_champion(
                DEFAULT_INPUT,
                date(2024, 6, 5),
                registered_model_name=registered_model_name,
                client=client,
                tracking_uri=tracking_uri,
            )
            self.assertGreaterEqual(after["prediction_mm_day"], 0)
            self.assertAlmostEqual(
                after["prediction_l_day"],
                after["prediction_mm_day"] * 10_000,
            )
            verify_edge(after, "after_rollback")
            print(
                "registry_demo="
                f"{registered_model_name} "
                f"runs={runs!r} "
                f"registrations={registrations!r} "
                f"versions={[item['version'] for item in registrations]!r} "
                f"before={before!r} rollback={rollback!r} after={after!r}"
            )


if __name__ == "__main__":
    unittest.main()
