"""Statistical unit tests using explicitly synthetic weather distributions."""

import math
import unittest

import numpy as np
import pandas as pd

from irrigation_edge_ai.data_drift import (
    EPSILON,
    DriftConfig,
    classify_score,
    compare_features,
    overall_status,
)


FEATURES = {"temperature_mean_c_lag_0d": "°C"}
FEATURE = next(iter(FEATURES))


class DataDriftTests(unittest.TestCase):
    def compare(self, reference, comparison, config=DriftConfig()):
        return compare_features(
            pd.DataFrame({FEATURE: reference}),
            pd.DataFrame({FEATURE: comparison}),
            FEATURES,
            config,
        )[0]

    def test_identical_distributions_are_stable_even_with_different_sample_sizes(self):
        reference = np.arange(100, dtype=float)
        result = self.compare(reference, np.repeat(reference, 2))
        self.assertEqual(result.score, 0.0)
        self.assertEqual(result.status, "STABLE")
        self.assertEqual(result.reference_count, 100)
        self.assertEqual(result.comparison_count, 200)
        self.assertTrue(all(
            bucket.reference_fraction == bucket.comparison_fraction
            for bucket in result.distribution
        ))
        self.assertEqual(overall_status((result,)), "STABLE")

    def test_shifted_distribution_is_drift_and_outliers_remain_in_the_histogram(self):
        reference = np.arange(100, dtype=float)
        result = self.compare(reference, reference + 1000)
        self.assertEqual(result.status, "DRIFT")
        self.assertGreaterEqual(result.score, result.drift_threshold)
        self.assertTrue(math.isfinite(result.score))
        self.assertEqual(result.distribution[-1].reference_fraction, 0.0)
        self.assertEqual(result.distribution[-1].comparison_fraction, 1.0)
        self.assertAlmostEqual(sum(bucket.reference_fraction for bucket in result.distribution), 1)
        self.assertAlmostEqual(sum(bucket.comparison_fraction for bucket in result.distribution), 1)
        self.assertEqual(overall_status((result,)), "DRIFT")

    def test_missing_invalid_and_infinite_values_are_counted_and_excluded(self):
        valid = list(range(30))
        reference = valid + [None, np.nan, np.inf, -np.inf, "invalide"]
        comparison = valid + [None, np.inf]
        result = self.compare(reference, comparison)
        self.assertEqual((result.reference_count, result.comparison_count), (30, 30))
        self.assertEqual((result.reference_missing, result.comparison_missing), (5, 2))
        self.assertEqual(result.score, 0.0)
        self.assertEqual(result.status, "STABLE")

    def test_insufficient_observations_have_no_score(self):
        result = self.compare(list(range(30)), list(range(19)) + [None])
        self.assertEqual(result.status, "UNAVAILABLE")
        self.assertIsNone(result.score)
        self.assertEqual(result.distribution, ())
        self.assertIn("insuffisantes", result.reason)
        self.assertEqual(result.comparison_count, 19)
        self.assertEqual(result.comparison_missing, 1)
        self.assertEqual(overall_status((result,)), "UNAVAILABLE")
        self.assertEqual(overall_status(()), "UNAVAILABLE")

    def test_constant_reference_identical_and_shifted(self):
        stable = self.compare([0] * 30, [0] * 30)
        self.assertEqual(stable.status, "STABLE")
        self.assertEqual(stable.score, 0.0)
        self.assertEqual(len(stable.distribution), 3)
        self.assertEqual(stable.distribution[1].label, "= 0.0")
        self.assertEqual(stable.distribution[1].reference_fraction, 1.0)
        shifted = self.compare([0] * 30, [1] * 30)
        self.assertEqual(shifted.status, "DRIFT")
        expected = 2 / (1 + 3 * EPSILON) * math.log((1 + EPSILON) / EPSILON)
        self.assertAlmostEqual(shifted.score, expected)

    def test_constant_reference_distinguishes_values_on_either_side(self):
        result = self.compare([5] * 30, [4] * 10 + [5] * 10 + [6] * 10)
        frequencies = [bucket.comparison_fraction for bucket in result.distribution]
        np.testing.assert_allclose(frequencies, [1 / 3, 1 / 3, 1 / 3])
        self.assertEqual(result.status, "DRIFT")

    def test_zero_inflation_is_separated_from_positive_values(self):
        reference = [0] * 80 + list(range(1, 21))
        comparison = [1] * 80 + list(range(1, 21))
        result = self.compare(reference, comparison)
        zero_bucket = next(bucket for bucket in result.distribution if bucket.label == "= 0.0")
        self.assertEqual(zero_bucket.reference_fraction, 0.8)
        self.assertEqual(zero_bucket.comparison_fraction, 0.0)
        self.assertEqual(result.status, "DRIFT")

    def test_absent_column_is_unavailable_independently_of_other_features(self):
        reference = pd.DataFrame({FEATURE: list(range(30))})
        comparison = pd.DataFrame({FEATURE: list(range(30)), "humidity": [60] * 30})
        stable, missing = compare_features(reference, comparison, {**FEATURES, "humidity": "%"})
        self.assertEqual(stable.status, "STABLE")
        self.assertEqual(missing.status, "UNAVAILABLE")
        self.assertIsNone(missing.score)
        self.assertIn("colonne absente", missing.reason)
        self.assertEqual(missing.reference_count, 0)
        self.assertEqual(missing.reference_missing, 30)
        self.assertEqual(missing.comparison_count, 30)
        self.assertEqual(overall_status((stable, missing)), "UNAVAILABLE")
        drift = self.compare([0] * 30, [1] * 30)
        self.assertEqual(overall_status((stable, missing, drift)), "DRIFT")

    def test_thresholds_are_inclusive_and_configurable(self):
        config = DriftConfig()
        self.assertEqual(classify_score(0.099, config), "STABLE")
        self.assertEqual(classify_score(0.10, config), "WARNING")
        self.assertEqual(classify_score(0.249, config), "WARNING")
        self.assertEqual(classify_score(0.25, config), "DRIFT")
        reference = [0] * 30
        comparison = [0] * 15 + [1] * 15
        score = self.compare(reference, comparison).score
        custom = DriftConfig(warning_threshold=score / 2, drift_threshold=score * 2)
        result = self.compare(reference, comparison, custom)
        self.assertEqual(result.score, score)
        self.assertEqual(result.status, "WARNING")
        self.assertEqual(result.warning_threshold, custom.warning_threshold)
        self.assertEqual(result.drift_threshold, custom.drift_threshold)
        unavailable = self.compare(reference, [0])
        self.assertEqual(overall_status((unavailable, result)), "WARNING")

    def test_invalid_settings_are_rejected(self):
        cases = (
            {"warning_threshold": 0.25, "drift_threshold": 0.25},
            {"warning_threshold": -0.10},
            {"drift_threshold": math.inf},
            {"warning_threshold": math.nan},
            {"window_days": 0},
            {"min_observations": 0},
            {"bins": 1},
            {"window_days": 1.5},
        )
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                DriftConfig(**case)

    def test_reference_bins_and_scores_are_reproducible(self):
        reference = np.arange(100, dtype=float)
        comparison = reference + 3
        first = self.compare(reference, comparison)
        self.assertEqual(first, self.compare(reference[::-1], comparison[::-1]))
        other = self.compare(reference, comparison + 1000)
        self.assertEqual(
            [bucket.label for bucket in first.distribution],
            [bucket.label for bucket in other.distribution],
        )
