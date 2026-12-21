import unittest
from datetime import date

from irrigation_edge_ai.modeling import (
    TARGET,
    _persistence_predictions,
    _raw_feature_matrix,
)
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS


class ModelingTests(unittest.TestCase):
    def test_persistence_uses_proxy_for_issue_date_across_split_boundary(self):
        all_rows = [
            {
                "issue_date": date(2023, 12, 30),
                "target_date": date(2023, 12, 31),
                TARGET: 0.0,
            },
            {
                "issue_date": date(2023, 12, 31),
                "target_date": date(2024, 1, 1),
                TARGET: 0.0,
            },
            {
                "issue_date": date(2024, 1, 1),
                "target_date": date(2024, 1, 2),
                TARGET: 0.35,
            },
        ]
        validation = all_rows[2:]

        self.assertEqual(_persistence_predictions(validation, all_rows), [0.0])

    def test_raw_feature_matrix_preserves_categorical_season(self):
        feature_row = {name: 1.0 for name in FEATURE_COLUMNS}
        feature_row["season"] = "été"

        matrix = _raw_feature_matrix([feature_row], FEATURE_COLUMNS)

        self.assertEqual(matrix.shape, (1, len(FEATURE_COLUMNS)))
        self.assertEqual(matrix[0, FEATURE_COLUMNS.index("season")], "été")


if __name__ == "__main__":
    unittest.main()
