import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from irrigation_edge_ai.temporal_preprocessing import (
    FEATURE_SCHEMA_VERSION,
    build_examples,
    build_preprocessor,
    create_temporal_splits,
    load_preprocessing,
    run_preprocessing,
    validate_no_target_overlap,
)
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS


def synthetic_rows(start=date(2021, 1, 1), count=1100):
    rows = []
    for index in range(count):
        day = start + timedelta(days=index)
        rows.append({
            "date": day,
            "temperature_mean_c": 10.0 + (index % 30),
            "precipitation_sum_mm": float(index % 8),
            "relative_humidity_mean_pct": 50.0 + (index % 20),
            "et0_fao_mm": 2.0 + (index % 5) * 0.25,
        })
    return rows


class TemporalPreprocessingTests(unittest.TestCase):
    def test_examples_are_chronological_and_j_plus_one(self):
        rows = synthetic_rows(count=1100)
        examples = build_examples(rows)
        dates = [row["issue_date"] for row in examples]
        self.assertEqual(dates, sorted(dates))
        self.assertTrue(all(
            row["target_date"] == row["issue_date"] + timedelta(days=1)
            for row in examples
        ))
        self.assertTrue(all(
            row["weather_cutoff_date"] <= row["issue_date"]
            for row in examples
        ))

    def test_three_partitions_dates_and_no_overlap(self):
        rows = synthetic_rows(count=1826)
        splits = create_temporal_splits(build_examples(rows))
        validate_no_target_overlap(splits)
        self.assertGreater(len(splits.train), 0)
        self.assertGreater(len(splits.validation), 0)
        self.assertGreater(len(splits.test), 0)

    def test_future_modification_does_not_change_train_features(self):
        rows = synthetic_rows(count=1100)
        examples_before = build_examples(rows)
        rows_future = [dict(row) for row in rows]
        rows_future[-1]["temperature_mean_c"] = 9999.0
        rows_future[-1]["precipitation_sum_mm"] = 9999.0
        examples_after = build_examples(rows_future)
        first = next(row for row in examples_before if row["issue_date"] == date(2021, 1, 10))
        second = next(row for row in examples_after if row["issue_date"] == date(2021, 1, 10))
        self.assertEqual(first, second)

    def test_missing_values_are_imputed_only_after_train_fit(self):
        feature_names = [name for name in FEATURE_COLUMNS if name != "season"] + ["season"]
        pipeline = build_preprocessor(feature_names)
        X_train = np.array([
            [1.0] * (len(feature_names) - 1) + ["hiver"],
            [3.0] * (len(feature_names) - 1) + ["printemps"],
        ], dtype=object)
        X_validation = np.array([
            [np.nan] * (len(feature_names) - 1) + ["été"],
        ], dtype=object)
        pipeline.fit(X_train)
        transformed = pipeline.transform(X_validation)
        values = transformed.toarray() if hasattr(transformed, "toarray") else transformed
        self.assertFalse(np.isnan(values).any())

    def test_preprocessor_statistics_use_only_train(self):
        feature_names = [name for name in FEATURE_COLUMNS if name != "season"] + ["season"]
        pipeline = build_preprocessor(feature_names)
        X_train = np.array([
            [1.0] * (len(feature_names) - 1) + ["hiver"],
            [3.0] * (len(feature_names) - 1) + ["hiver"],
        ], dtype=object)
        pipeline.fit(X_train)
        transformer = pipeline.named_steps["preprocessing"]
        numeric = transformer.named_transformers_["numeric"].named_steps["scaler"]
        np.testing.assert_allclose(numeric.mean_, [2.0] * (len(feature_names) - 1))

    def test_pipeline_save_reload_and_matrix_alignment(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            source = output / "weather.csv"
            with source.open("w", newline="", encoding="utf-8") as target:
                import csv
                columns = [
                    "date", "temperature_mean_c", "precipitation_sum_mm",
                    "relative_humidity_mean_pct", "et0_fao_mm",
                ]
                writer = csv.DictWriter(target, fieldnames=columns)
                writer.writeheader()
                for row in synthetic_rows(count=1826):
                    writer.writerow({
                        "date": row["date"].isoformat(),
                        "temperature_mean_c": row["temperature_mean_c"],
                        "precipitation_sum_mm": row["precipitation_sum_mm"],
                        "relative_humidity_mean_pct": row["relative_humidity_mean_pct"],
                        "et0_fao_mm": row["et0_fao_mm"],
                    })
            processed = output / "processed"
            result = run_preprocessing(source, processed)
            loaded = load_preprocessing(processed)
            schema = json.loads(
                (processed / "variable_schema.json").read_text(encoding="utf-8")
            )
            self.assertEqual(result.X_train.shape[0], result.y_train.shape[0])
            self.assertEqual(loaded["X_train"].shape, result.X_train.shape)
            self.assertIn("pipeline", loaded)
            self.assertEqual(schema["schema_version"], FEATURE_SCHEMA_VERSION)
            self.assertEqual(
                loaded["metadata"]["feature_schema_version"],
                FEATURE_SCHEMA_VERSION,
            )

    def test_reproducibility_of_pipeline(self):
        feature_names = [name for name in FEATURE_COLUMNS if name != "season"] + ["season"]
        pipeline = build_preprocessor(feature_names)
        X = np.array([
            [float(i)] * (len(feature_names) - 1) + ["hiver"]
            for i in range(20)
        ], dtype=object)
        first = pipeline.fit_transform(X)
        second = build_preprocessor(feature_names).fit_transform(X)
        first_values = first.toarray() if hasattr(first, "toarray") else first
        second_values = second.toarray() if hasattr(second, "toarray") else second
        np.testing.assert_allclose(first_values, second_values)


if __name__ == "__main__":
    unittest.main()
