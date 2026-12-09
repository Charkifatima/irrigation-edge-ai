import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "clean_tmg15.py"
SOURCE = ROOT / "datasets" / "tmg14" / "weather_2021_2025.csv"


class TMGROUP15CleaningTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workdir = Path(self.temp.name)

        source_dir = self.workdir / "datasets" / "tmg14"
        source_dir.mkdir(parents=True)

        shutil.copy2(SOURCE, source_dir / SOURCE.name)

        self.source_copy = source_dir / SOURCE.name

    def tearDown(self):
        self.temp.cleanup()

    def run_cleaning(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT)],
            cwd=self.workdir,
            capture_output=True,
            text=True,
            encoding="utf-8", errors="replace",
        )

    def test_successful_cleaning(self):
        original_hash = hashlib.sha256(
            self.source_copy.read_bytes()
        ).hexdigest()

        result = self.run_cleaning()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        output = self.workdir / "data" / "processed" / "weather_clean.csv"
        report_md = self.workdir / "reports" / "tmg15" / "quality_report.md"
        report_json = self.workdir / "reports" / "tmg15" / "quality_report.json"

        self.assertTrue(output.exists())
        self.assertTrue(report_md.exists())
        self.assertTrue(report_json.exists())

        cleaned = pd.read_csv(output)

        self.assertEqual(len(cleaned), 1826)
        self.assertNotIn("missing_variables", cleaned.columns)

        final_hash = hashlib.sha256(
            self.source_copy.read_bytes()
        ).hexdigest()

        self.assertEqual(original_hash, final_hash)

    def test_duplicate_dates_are_rejected(self):
        df = pd.read_csv(self.source_copy)
        df.loc[1, "date"] = df.loc[0, "date"]
        df.to_csv(self.source_copy, index=False)

        result = self.run_cleaning()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Dates dupliqu", result.stdout)

    def test_negative_precipitation_is_rejected(self):
        df = pd.read_csv(self.source_copy)
        df.loc[0, "precipitation_sum_mm"] = -5
        df.to_csv(self.source_copy, index=False)

        result = self.run_cleaning()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Valeurs n", result.stdout)


if __name__ == "__main__":
    unittest.main()
