"""Opt-in real MLflow Registry exercise with two independently trained models."""

from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import tempfile
import unittest
import uuid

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
        from mlflow.artifacts import download_artifacts
        from mlflow.tracking import MlflowClient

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
