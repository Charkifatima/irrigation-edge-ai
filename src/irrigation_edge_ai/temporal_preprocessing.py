"""Reproducible, leakage-safe J-to-J+1 temporal preprocessing."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import joblib
import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from .agronomic_baseline import generate_proxy
from .weather_features import FEATURE_COLUMNS, build_weather_features

DEFAULT_SOURCE = Path("datasets/tmg14/weather_2021_2025.csv")
DEFAULT_OUTPUT = Path("data/processed/tmg17")
TARGET_COLUMN = "net_irrigation_proxy_mm_day"
FEATURE_SCHEMA_VERSION = 2
TRAIN_BOUNDS = (date(2021, 1, 1), date(2023, 12, 31))
VALIDATION_BOUNDS = (date(2024, 1, 1), date(2024, 12, 31))
TEST_BOUNDS = (date(2025, 1, 1), date(2025, 12, 31))
REQUIRED_COLUMNS = (
    "date",
    "temperature_mean_c",
    "precipitation_sum_mm",
    "relative_humidity_mean_pct",
    "et0_fao_mm",
)


class TemporalPreprocessingError(ValueError):
    """Invalid input or temporal preprocessing configuration."""


@dataclass(frozen=True)
class TemporalSplits:
    train: tuple[Mapping[str, object], ...]
    validation: tuple[Mapping[str, object], ...]
    test: tuple[Mapping[str, object], ...]


@dataclass(frozen=True)
class TemporalPreprocessingResult:
    X_train: np.ndarray
    y_train: np.ndarray
    X_validation: np.ndarray
    y_validation: np.ndarray
    X_test: np.ndarray
    y_test: np.ndarray
    pipeline: Pipeline
    feature_names: tuple[str, ...]
    metadata: dict[str, object]
    splits: TemporalSplits


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_weather_dataset(path: Path) -> list[dict[str, object]]:
    """Load and validate a daily weather CSV accepted by future cleaned datasets."""
    try:
        source = path.open("r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise TemporalPreprocessingError(f"Impossible d'ouvrir {path}: {exc}") from exc

    with source:
        reader = csv.DictReader(source)
        missing = [name for name in REQUIRED_COLUMNS if name not in (reader.fieldnames or [])]
        if missing:
            raise TemporalPreprocessingError(
                "Colonnes météo manquantes: " + ", ".join(missing)
            )

        rows: list[dict[str, object]] = []
        seen: set[date] = set()
        for line_number, row in enumerate(reader, start=2):
            try:
                day = date.fromisoformat(row["date"])
            except (KeyError, TypeError, ValueError) as exc:
                raise TemporalPreprocessingError(
                    f"Ligne {line_number}: date invalide."
                ) from exc
            if day in seen:
                raise TemporalPreprocessingError(
                    f"Ligne {line_number}: date dupliquée {day}."
                )
            seen.add(day)
            converted: dict[str, object] = {"date": day}
            for column in REQUIRED_COLUMNS[1:]:
                value = row.get(column, "")
                if value is None or value == "":
                    converted[column] = None
                    continue
                try:
                    number = float(value)
                except ValueError as exc:
                    raise TemporalPreprocessingError(
                        f"Ligne {line_number}: {column} doit être numérique."
                    ) from exc
                if not math.isfinite(number):
                    raise TemporalPreprocessingError(
                        f"Ligne {line_number}: {column} doit être fini."
                    )
                converted[column] = number
            rows.append(converted)

    rows.sort(key=lambda row: row["date"])
    if not rows:
        raise TemporalPreprocessingError("Le dataset météo est vide.")
    for previous, current in zip(rows, rows[1:]):
        if (current["date"] - previous["date"]).days != 1:
            raise TemporalPreprocessingError(
                f"Dates météo non quotidiennes entre {previous['date']} et {current['date']}."
            )
    return rows


def _proxy_targets(
    weather_rows: Sequence[Mapping[str, object]],
) -> dict[date, float]:
    proxy_rows = generate_proxy(
        (
            {
                "date": row["date"],
                "et0_fao_mm": row["et0_fao_mm"],
                "precipitation_sum_mm": row["precipitation_sum_mm"],
            }
            for row in weather_rows
        )
    )
    return {
        date.fromisoformat(str(row["date"])): float(row[TARGET_COLUMN])
        for row in proxy_rows
    }


def build_examples(
    weather_rows: Sequence[Mapping[str, object]],
    *,
    availability_delay_days: int = 0,
) -> tuple[Mapping[str, object], ...]:
    """Build J -> J+1 examples without exposing target-day weather features."""
    if type(availability_delay_days) is not int or availability_delay_days < 0:
        raise TemporalPreprocessingError(
            "availability_delay_days doit être un entier positif ou nul."
        )
    incomplete_proxy_inputs = [
        row["date"]
        for row in weather_rows
        if row.get("et0_fao_mm") is None
        or row.get("precipitation_sum_mm") is None
    ]
    if incomplete_proxy_inputs:
        raise TemporalPreprocessingError(
            "La cible proxy nécessite ET0 et précipitations; "
            f"première date invalide: {incomplete_proxy_inputs[0]}."
        )

    weather_for_features = (
        {
            "date": str(row["date"]),
            **{column: row.get(column) for column in REQUIRED_COLUMNS[1:]},
        }
        for row in weather_rows
    )
    weather_rows_list = list(weather_for_features)
    proxy_targets = _proxy_targets(weather_rows)
    issue_dates = [row["date"] for row in weather_rows]
    if issue_dates[-1] < issue_dates[0]:
        raise TemporalPreprocessingError("Les dates météo ne sont pas triées.")

    examples: list[Mapping[str, object]] = []
    for feature_row in build_weather_features(
        weather_rows_list,
        issue_dates,
        weather_source="tmg14_weather_2021_2025",
        availability_delay_days=availability_delay_days,
    ):
        target_date = feature_row["target_date"]
        if target_date > weather_rows[-1]["date"]:
            continue
        example = dict(feature_row)
        example[TARGET_COLUMN] = proxy_targets.get(target_date, 0.0)
        examples.append(example)
    return tuple(examples)


def create_temporal_splits(
    examples: Iterable[Mapping[str, object]],
) -> TemporalSplits:
    """Split by issue year and remove every example crossing a partition border."""
    grouped: dict[str, list[Mapping[str, object]]] = {
        "train": [],
        "validation": [],
        "test": [],
    }
    bounds = {
        "train": TRAIN_BOUNDS,
        "validation": VALIDATION_BOUNDS,
        "test": TEST_BOUNDS,
    }
    for example in examples:
        issue_date = example["issue_date"]
        target_date = example["target_date"]
        if target_date != issue_date + timedelta(days=1):
            raise TemporalPreprocessingError(
                f"Horizon J+1 invalide: {issue_date} -> {target_date}"
            )
        for name, (start, end) in bounds.items():
            if start <= issue_date <= end and start <= target_date <= end:
                grouped[name].append(example)
                break

    train = tuple(sorted(grouped["train"], key=lambda row: row["issue_date"]))
    validation = tuple(sorted(grouped["validation"], key=lambda row: row["issue_date"]))
    test = tuple(sorted(grouped["test"], key=lambda row: row["issue_date"]))
    for name, rows in (("train", train), ("validation", validation), ("test", test)):
        dates = [row["issue_date"] for row in rows]
        if dates != sorted(dates):
            raise TemporalPreprocessingError(f"Partition {name} non chronologique.")
        if len(dates) != len(set(dates)):
            raise TemporalPreprocessingError(f"Dates dupliquées dans la partition {name}.")
    return TemporalSplits(train=train, validation=validation, test=test)


def validate_no_target_overlap(splits: TemporalSplits) -> None:
    target_sets = [
        {row["target_date"] for row in rows}
        for rows in (splits.train, splits.validation, splits.test)
    ]
    for left in range(3):
        for right in range(left + 1, 3):
            overlap = target_sets[left] & target_sets[right]
            if overlap:
                raise TemporalPreprocessingError(
                    f"Chevauchement des cibles: {sorted(overlap)[0]}"
                )


def _rows_to_arrays(
    rows: Sequence[Mapping[str, object]],
) -> tuple[list[str], np.ndarray, np.ndarray]:
    numeric_columns = [
        name for name in FEATURE_COLUMNS if name not in {"season"}
    ]
    matrix = np.array(
        [
            [
                float(row[name]) if row.get(name) is not None else np.nan
                for name in numeric_columns
            ]
            + [str(row["season"])]
            for row in rows
        ],
        dtype=object,
    )
    target = np.array(
        [float(row[TARGET_COLUMN]) for row in rows],
        dtype=np.float64,
    )
    feature_names = tuple(numeric_columns) + ("season",)
    return list(feature_names), matrix, target


def build_preprocessor(feature_names: Sequence[str]) -> Pipeline:
    numeric_indices = [
        index for index, name in enumerate(feature_names) if name != "season"
    ]
    categorical_index = feature_names.index("season")
    numeric_pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
        ]
    )
    categorical_pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="most_frequent")),
            ("one_hot", OneHotEncoder(handle_unknown="ignore")),
        ]
    )
    transformer = ColumnTransformer(
        transformers=[
            ("numeric", numeric_pipeline, numeric_indices),
            ("categorical", categorical_pipeline, [categorical_index]),
        ]
    )
    return Pipeline([("preprocessing", transformer)])


def preprocess_and_split(
    splits: TemporalSplits,
) -> tuple[Pipeline, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, tuple[str, ...]]:
    validate_no_target_overlap(splits)
    _, X_train_raw, y_train = _rows_to_arrays(splits.train)
    _, X_validation_raw, y_validation = _rows_to_arrays(splits.validation)
    _, X_test_raw, y_test = _rows_to_arrays(splits.test)

    numeric_names = [name for name in FEATURE_COLUMNS if name != "season"]
    feature_names = tuple(numeric_names) + ("season",)
    pipeline = build_preprocessor(feature_names)
    X_train = pipeline.fit_transform(X_train_raw)
    X_validation = pipeline.transform(X_validation_raw)
    X_test = pipeline.transform(X_test_raw)
    return (
        pipeline,
        X_train,
        y_train,
        X_validation,
        y_validation,
        X_test,
        y_test,
        feature_names,
    )


def run_preprocessing(
    source_path: Path = DEFAULT_SOURCE,
    output_dir: Path = DEFAULT_OUTPUT,
) -> TemporalPreprocessingResult:
    rows = load_weather_dataset(source_path)
    examples = build_examples(rows)
    splits = create_temporal_splits(examples)
    validate_no_target_overlap(splits)
    (
        pipeline,
        X_train,
        y_train,
        X_validation,
        y_validation,
        X_test,
        y_test,
        feature_names,
    ) = preprocess_and_split(splits)

    if X_train.shape[0] != y_train.shape[0]:
        raise TemporalPreprocessingError("Alignement train X/y invalide.")
    if X_validation.shape[0] != y_validation.shape[0]:
        raise TemporalPreprocessingError("Alignement validation X/y invalide.")
    if X_test.shape[0] != y_test.shape[0]:
        raise TemporalPreprocessingError("Alignement test X/y invalide.")

    source_sha256 = sha256_file(source_path)
    counts = {
        "train": len(splits.train),
        "validation": len(splits.validation),
        "test": len(splits.test),
    }
    bounds = {
        "train": [str(TRAIN_BOUNDS[0]), str(TRAIN_BOUNDS[1])],
        "validation": [str(VALIDATION_BOUNDS[0]), str(VALIDATION_BOUNDS[1])],
        "test": [str(TEST_BOUNDS[0]), str(TEST_BOUNDS[1])],
    }
    metadata: dict[str, object] = {
        "source_path": str(source_path),
        "source_sha256": source_sha256,
        "target": {
            "name": TARGET_COLUMN,
            "description": "proxy agronomique",
            "unit": "mm/jour",
            "protocol": "FAO-56-inspired tomato water balance from TMGROUP-18",
        },
        "horizon_days": 1,
        "issue_date_column": "issue_date",
        "target_date_column": "target_date",
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "availability_delay_days": 0,
        "bounds": bounds,
        "partition_counts": counts,
        "feature_names": list(feature_names),
        "excluded_issue_dates": {
            "train": "2023-12-31 and later issue dates whose target leaves train",
            "validation": "2024-12-31 whose target leaves validation",
            "test": "2025-12-31 has no target in the source period",
        },
        "reproducible": True,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    np.save(output_dir / "X_train.npy", X_train)
    np.save(output_dir / "y_train.npy", y_train)
    np.save(output_dir / "X_validation.npy", X_validation)
    np.save(output_dir / "y_validation.npy", y_validation)
    np.save(output_dir / "X_test.npy", X_test)
    np.save(output_dir / "y_test.npy", y_test)
    np.savez_compressed(
        output_dir / "temporal_splits.npz",
        train_issue_dates=np.array(
            [row["issue_date"].isoformat() for row in splits.train]
        ),
        train_target_dates=np.array(
            [row["target_date"].isoformat() for row in splits.train]
        ),
        validation_issue_dates=np.array(
            [row["issue_date"].isoformat() for row in splits.validation]
        ),
        validation_target_dates=np.array(
            [row["target_date"].isoformat() for row in splits.validation]
        ),
        test_issue_dates=np.array(
            [row["issue_date"].isoformat() for row in splits.test]
        ),
        test_target_dates=np.array(
            [row["target_date"].isoformat() for row in splits.test]
        ),
    )
    joblib.dump(pipeline, output_dir / "preprocessing_pipeline.joblib")
    _write_json(output_dir / "variable_schema.json", {
        "feature_names": list(feature_names),
        "schema_version": FEATURE_SCHEMA_VERSION,
        "target": "net_irrigation_proxy_mm_day",
        "target_unit": "mm/jour",
        "target_type": "proxy agronomique",
    })
    _write_json(output_dir / "temporal_bounds.json", bounds)
    _write_json(output_dir / "partition_counts.json", counts)
    _write_json(output_dir / "dataset_metadata.json", metadata)
    return TemporalPreprocessingResult(
        X_train=X_train,
        y_train=y_train,
        X_validation=X_validation,
        y_validation=y_validation,
        X_test=X_test,
        y_test=y_test,
        pipeline=pipeline,
        feature_names=feature_names,
        metadata=metadata,
        splits=splits,
    )


def load_preprocessing(output_dir: Path = DEFAULT_OUTPUT) -> dict[str, object]:
    """Load exported matrices and pipeline for TMGROUP-19."""
    pipeline = joblib.load(output_dir / "preprocessing_pipeline.joblib")
    metadata = _read_json(output_dir / "dataset_metadata.json")
    schema = _read_json(output_dir / "variable_schema.json")
    return {
        "X_train": np.load(output_dir / "X_train.npy"),
        "y_train": np.load(output_dir / "y_train.npy"),
        "X_validation": np.load(output_dir / "X_validation.npy"),
        "y_validation": np.load(output_dir / "y_validation.npy"),
        "X_test": np.load(output_dir / "X_test.npy"),
        "y_test": np.load(output_dir / "y_test.npy"),
        "pipeline": pipeline,
        "feature_names": tuple(schema["feature_names"]),
        "metadata": metadata,
    }


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    result = run_preprocessing(args.input, args.output)
    print(json.dumps(result.metadata, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
