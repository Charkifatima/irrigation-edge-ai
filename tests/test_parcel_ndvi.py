from datetime import date, datetime, timezone
import importlib.util
from pathlib import Path
import tempfile
import unittest

import numpy as np

if importlib.util.find_spec("rasterio"):
    import rasterio
    from rasterio.transform import from_origin

    script = Path(__file__).resolve().parents[1] / "scripts" / "parcel_ndvi.py"
    spec = importlib.util.spec_from_file_location("parcel_ndvi", script)
    ndvi = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ndvi)


@unittest.skipUnless(importlib.util.find_spec("rasterio"), "Installer rasterio pour le pilote NDVI")
class ParcelNdviTests(unittest.TestCase):
    def test_window_applies_offsets_and_excludes_cloud_and_shadow(self):
        with tempfile.TemporaryDirectory() as temp:
            scene = {
                "id": "synthetic",
                "properties": {
                    "datetime": "2025-11-01T10:00:00Z",
                    "created": "2025-11-01T12:00:00Z",
                },
                "assets": {},
            }
            for name, data in (
                ("red", [[2000, 2000], [2000, 2000]]),
                ("nir", [[4000, 4000], [4000, 4000]]),
                ("scl", [[4, 9], [3, 5]]),
            ):
                path = Path(temp) / f"{name}.tif"
                with rasterio.open(
                    path, "w", driver="GTiff", width=2, height=2, count=1,
                    crs="EPSG:4326", transform=from_origin(0, 2, 1, 1),
                    dtype="uint16", nodata=0,
                ) as raster:
                    raster.write(np.array(data, dtype="uint16"), 1)
                scene["assets"][name] = {
                    "href": str(path),
                    "raster:bands": [{"scale": 0.0001, "offset": -0.1, "nodata": 0}],
                }
            result = ndvi.read_scene(scene, (0, 0, 2, 2))
        self.assertEqual(result["valid_pixels"], 2)
        self.assertEqual(result["total_pixels"], 4)
        self.assertAlmostEqual(result["ndvi_mean"], 0.5)

    def test_no_future_publication_and_no_stale_observation(self):
        scene = {
            "scene_id": "pilot",
            "acquired_at": datetime(2025, 11, 1, 3, tzinfo=timezone.utc),
            "available_at": datetime(2025, 11, 1, 8, tzinfo=timezone.utc),
            "ndvi_mean": 0.4,
            "valid_fraction": 1,
        }
        first, second, third = ndvi.daily_rows(
            [scene], date(2025, 11, 1), date(2025, 11, 3), "pilot", 1, 0.2
        )
        self.assertNotIn("ndvi_mean", first)
        self.assertEqual(second["ndvi_mean"], 0.4)
        self.assertEqual(second["age_days"], 1)
        self.assertNotIn("ndvi_mean", third)
