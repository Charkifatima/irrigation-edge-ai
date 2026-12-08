import math
from datetime import date
import unittest

from irrigation_edge_ai.agronomic_baseline import (
    CALENDAR,
    SOIL,
    BaselineInputError,
    crop_coefficient,
    daily_water_balance,
    generate_proxy,
    persistence_metrics,
)


class AgronomicBaselineTest(unittest.TestCase):
    def test_crop_coefficient_curve_follows_stage_boundaries(self):
        self.assertAlmostEqual(crop_coefficient(0), 0.60)
        self.assertAlmostEqual(crop_coefficient(29), 0.60)
        self.assertAlmostEqual(crop_coefficient(30), 0.60 + 0.55 / 40)
        self.assertAlmostEqual(crop_coefficient(69), 1.15)
        self.assertAlmostEqual(crop_coefficient(70), 1.15)
        self.assertAlmostEqual(crop_coefficient(114), 1.15)
        self.assertAlmostEqual(crop_coefficient(144), 0.70)
        with self.assertRaises(ValueError):
            crop_coefficient(CALENDAR.total_days)

    def test_daily_water_balance_accounts_for_storage_rain_and_litres(self):
        result = daily_water_balance(
            et0_mm_day=4.0,
            precipitation_mm_day=0.0,
            kc=1.15,
            depletion_start_mm=28.0,
            area_m2=10_000,
        )
        self.assertAlmostEqual(result["etc_mm_day"], 4.6)
        self.assertAlmostEqual(result["net_irrigation_proxy_mm_day"], 3.8)
        self.assertAlmostEqual(result["net_irrigation_proxy_l_day"], 38_000)
        self.assertAlmostEqual(result["dr_end_mm"], SOIL.readily_available_water_mm)

    def test_effective_rain_is_limited_by_current_root_zone_deficit(self):
        result = daily_water_balance(
            et0_mm_day=4.0,
            precipitation_mm_day=20.0,
            kc=0.60,
            depletion_start_mm=10.0,
            area_m2=10_000,
        )
        self.assertAlmostEqual(result["effective_rain_mm_day"], 12.4)
        self.assertAlmostEqual(result["surplus_rain_drainage_mm_day"], 7.6)
        self.assertEqual(result["net_irrigation_proxy_mm_day"], 0.0)
        self.assertEqual(result["dr_end_mm"], 0.0)

    def test_persistence_metrics_use_previous_day_within_each_crop_year(self):
        rows = [
            {"crop_year": 2024, "net_irrigation_proxy_mm_day": 1.0},
            {"crop_year": 2024, "net_irrigation_proxy_mm_day": 3.0},
            {"crop_year": 2024, "net_irrigation_proxy_mm_day": 2.0},
            {"crop_year": 2025, "net_irrigation_proxy_mm_day": 50.0},
        ]
        metrics = persistence_metrics(rows)
        self.assertEqual(metrics["evaluation_days"], 2)
        self.assertAlmostEqual(metrics["mae_mm_day"], 1.5)
        self.assertAlmostEqual(metrics["rmse_mm_day"], math.sqrt(2.5))

    def test_incomplete_crop_season_is_rejected(self):
        rows = [
            {
                "date": date(2024, 4, 1),
                "et0_fao_mm": 4.0,
                "precipitation_sum_mm": 0.0,
            }
        ]
        with self.assertRaisesRegex(BaselineInputError, "Saison 2024 incomplète"):
            generate_proxy(rows)


if __name__ == "__main__":
    unittest.main()
