"""Tests locaux du contrat de vérification MLflow, sans serveur actif."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from irrigation_edge_ai import mlflow_smoke


class FakeMlflowClient:
    def __init__(
        self,
        *,
        metric=mlflow_smoke.DEMO_METRIC["demo_score"],
        artifact=mlflow_smoke.DEMO_ARTIFACT,
    ):
        self.metric = metric
        self.artifact = artifact

    def get_run(self, run_id):
        return SimpleNamespace(
            info=SimpleNamespace(status="FINISHED"),
            data=SimpleNamespace(
                params=mlflow_smoke.DEMO_PARAMS,
                tags=mlflow_smoke.RUN_TAGS,
                metrics={"demo_score": self.metric},
            ),
        )

    def download_artifacts(self, run_id, artifact_path, dst_path):
        path = Path(dst_path, artifact_path)
        path.write_text(
            json.dumps(self.artifact),
            encoding="utf-8",
        )
        return str(path)


class MlflowSmokeTest(unittest.TestCase):
    def test_tracking_uri_argument_overrides_environment(self):
        with patch.dict("os.environ", {"MLFLOW_TRACKING_URI": "http://env:5000"}):
            args = mlflow_smoke.parse_args(["--tracking-uri", "http://cli:5000"])
        self.assertEqual(args.tracking_uri, "http://cli:5000")

    def test_tracking_uri_uses_environment_when_argument_is_absent(self):
        with patch.dict("os.environ", {"MLFLOW_TRACKING_URI": "http://env:5000"}):
            args = mlflow_smoke.parse_args([])
        self.assertEqual(args.tracking_uri, "http://env:5000")

    def test_tracking_uri_rejects_empty_environment_value(self):
        with patch.dict("os.environ", {"MLFLOW_TRACKING_URI": ""}):
            with self.assertRaises(SystemExit) as error:
                mlflow_smoke.parse_args([])
        self.assertEqual(error.exception.code, 2)

    def test_verify_run_checks_parameters_metrics_tags_and_artifact(self):
        mlflow_smoke.verify_run(FakeMlflowClient(), "demo-run")

    def test_verify_run_rejects_incorrect_metric(self):
        with self.assertRaisesRegex(RuntimeError, "Métrique absente"):
            mlflow_smoke.verify_run(FakeMlflowClient(metric=0.0), "demo-run")

    def test_verify_run_rejects_incorrect_artifact_content(self):
        with self.assertRaisesRegex(RuntimeError, "Contenu d’artefact inattendu"):
            mlflow_smoke.verify_run(
                FakeMlflowClient(artifact={"data_kind": "incorrect"}),
                "demo-run",
            )


if __name__ == "__main__":
    unittest.main()
