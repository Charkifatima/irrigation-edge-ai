import json
import tempfile
import unittest

from pathlib import Path
from datetime import datetime, timezone, timedelta

from irrigation_edge_ai.cache_quality import check_cache_freshness


class CacheQualityTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "metadata.json"
        self.now = datetime.now(timezone.utc)

    def write_metadata(self, hours):
        downloaded = self.now - timedelta(hours=hours)

        self.path.write_text(
            json.dumps({
                "downloaded_at_utc": downloaded.isoformat()
            }),
            encoding="utf-8",
        )

    def test_fresh_cache(self):
        self.write_metadata(2)
        result = check_cache_freshness(self.path, now=self.now)
        self.assertEqual(result["status"], "fresh")

    def test_stale_cache(self):
        self.write_metadata(72)
        result = check_cache_freshness(self.path, now=self.now)
        self.assertEqual(result["status"], "stale")
        self.assertFalse(result["usable_for_freshness"])

    def test_missing_metadata(self):
        result = check_cache_freshness(self.path, now=self.now)
        self.assertEqual(result["status"], "invalid")

    def test_invalid_metadata(self):
        self.path.write_text("invalid JSON")
        result = check_cache_freshness(self.path, now=self.now)
        self.assertEqual(result["status"], "invalid")

    def test_future_timestamp(self):
        self.write_metadata(-2)
        result = check_cache_freshness(self.path, now=self.now)
        self.assertEqual(result["status"], "invalid")

    def test_custom_threshold(self):
        self.write_metadata(25)
        result = check_cache_freshness(
            self.path,
            max_age_hours=24,
            now=self.now,
        )
        self.assertEqual(result["status"], "stale")

    def test_invalid_threshold(self):
        with self.assertRaises(ValueError):
            check_cache_freshness(self.path, max_age_hours=0)


if __name__ == "__main__":
    unittest.main()
