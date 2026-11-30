"""Test HTTP MLflow opt-in, activé par RUN_MLFLOW_INTEGRATION=1."""
import os
import subprocess
import sys
import unittest


@unittest.skipUnless(
    os.environ.get("RUN_MLFLOW_INTEGRATION") == "1",
    "définir RUN_MLFLOW_INTEGRATION=1 avec un serveur MLflow actif",
)
class MlflowIntegrationTest(unittest.TestCase):
    def test_http_tracking_smoke_or_existing_run_persistence(self):
        command = [sys.executable, "-m", "irrigation_edge_ai.mlflow_smoke"]
        run_id = os.environ.get("MLFLOW_SMOKE_RUN_ID")
        if run_id:
            command.extend(["--verify-run-id", run_id])

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("verification=passed", result.stdout)
        self.assertIn("run_id=", result.stdout)


if __name__ == "__main__":
    unittest.main()
