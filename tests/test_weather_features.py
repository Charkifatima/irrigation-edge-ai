import unittest
from datetime import date, timedelta

from irrigation_edge_ai.weather_features import WEATHER_COLUMNS, build_weather_features


class WeatherFeaturesTests(unittest.TestCase):
    def setUp(self):
        self.start = date(2024, 12, 24)
        self.rows = [
            {"date": (self.start + timedelta(days=i)).isoformat(),
             **dict.fromkeys(WEATHER_COLUMNS, str(i + 1))}
            for i in range(9)
        ]
        self.issue_date = date(2024, 12, 31)

    def features(self, rows, delay=0, issue_date=None):
        return next(iter(build_weather_features(
            rows, [issue_date or self.issue_date],
            weather_source="test", availability_delay_days=delay,
        )))

    def test_future_weather_cannot_change_past_features(self):
        expected = self.features(self.rows)
        self.rows[-1]["precipitation_sum_mm"] = "9999"
        self.assertEqual(expected, self.features(self.rows))
        self.assertEqual(expected, self.features(self.rows[:-1]))

    def test_rollover_lags_windows_and_types(self):
        row = self.features(reversed(self.rows))
        self.assertEqual(row["target_date"], date(2025, 1, 1))
        self.assertEqual(row["horizon_days"], 1)
        self.assertEqual(row["month"], 1)
        self.assertEqual(row["season"], "hiver")
        self.assertEqual(row["day_of_year_sin"], 0)
        self.assertIsInstance(row["temperature_mean_c_lag_0d"], float)
        self.assertEqual(row["temperature_mean_c_lag_0d"], 8)
        self.assertEqual(row["temperature_mean_c_lag_7d"], 1)
        self.assertEqual(row["precipitation_sum_mm_7d_sum"], 35)
        self.assertEqual(row["et0_fao_mm_7d_mean"], 5)

    def test_calendar_gap_and_null_are_not_imputed(self):
        self.rows[-2]["et0_fao_mm"] = ""
        row = self.features(self.rows[:4] + self.rows[5:])
        self.assertIsNone(row["precipitation_sum_mm_lag_3d"])
        self.assertIsNone(row["precipitation_sum_mm_7d_sum"])
        self.assertIsNone(row["et0_fao_mm_lag_0d"])
        first_day = self.features(self.rows, issue_date=self.start)
        self.assertEqual(first_day["temperature_mean_c_lag_0d"], 1)
        self.assertIsNone(first_day["temperature_mean_c_lag_7d"])
        self.assertIsNone(first_day["temperature_mean_c_7d_mean"])

    def test_publication_delay_hides_recent_aggregates(self):
        row = self.features(self.rows, delay=1)
        self.assertEqual(row["weather_cutoff_date"], date(2024, 12, 30))
        self.assertIsNone(row["temperature_mean_c_lag_0d"])
        self.assertEqual(row["temperature_mean_c_lag_1d"], 7)
        self.assertIsNone(row["temperature_mean_c_7d_mean"])

    def test_rejects_duplicate_dates_and_negative_delay(self):
        with self.assertRaisesRegex(ValueError, "Duplicate weather date"):
            self.features(self.rows + self.rows[:1])
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            self.features(self.rows, delay=-1)
