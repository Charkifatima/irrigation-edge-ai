"""Train and run CPU-only next-day irrigation-proxy forecasting models."""

from __future__ import annotations

import argparse
import csv
from datetime import date, timedelta
import json
import logging
import math
from pathlib import Path
import platform
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

import numpy as np

from .experiment_tracking import log_training_runs
from .temporal_preprocessing import (
    FEATURE_SCHEMA_VERSION,
    TARGET_COLUMN,
    TemporalPreprocessingError,
    load_weather_dataset,
    run_preprocessing,
)
from .weather_features import FEATURE_COLUMNS, build_weather_features


TARGET = TARGET_COLUMN
SEED = 42
DEFAULT_INPUT = Path("datasets/tmg14/weather_2021_2025.csv")
DEFAULT_PREPROCESSING_DIR = Path("data/processed/tmg17")


class ModelingError(Exception):
    """Invalid input or unavailable optional dependency for model training."""


logger = logging.getLogger(__name__)


def _scores(actual: Sequence[float], predicted: Sequence[float]) -> dict[str, float]:
    if len(actual) != len(predicted) or not actual:
        raise ModelingError("Les prédictions et cibles doivent avoir la même taille.")
    errors = [prediction - target for target, prediction in zip(actual, predicted)]
    return {
        "mae_mm_day": sum(abs(error) for error in errors) / len(errors),
        "rmse_mm_day": math.sqrt(sum(error * error for error in errors) / len(errors)),
    }


def _persistence_predictions(
    validation_rows: Sequence[Mapping[str, object]],
    all_rows: Sequence[Mapping[str, object]],
) -> list[float]:
    proxy_by_date = {row["target_date"]: float(row[TARGET]) for row in all_rows}
    # TMGROUP-17 drops cross-year examples; TMGROUP-18 defines off-season
    # proxy values as zero for the first issue day of each partition.
    return [
        proxy_by_date.get(issue_date, 0.0)
        for issue_date in (row["issue_date"] for row in validation_rows)
    ]


def _raw_feature_matrix(
    rows: Sequence[Mapping[str, object]],
    feature_names: Sequence[str],
) -> np.ndarray:
    return np.asarray(
        [
            [
                str(row[name])
                if name == "season"
                else (float(row[name]) if row.get(name) is not None else np.nan)
                for name in feature_names
            ]
            for row in rows
        ],
        dtype=object,
    )


def _candidate_models(seed: int) -> dict[str, Any]:
    try:
        from sklearn.ensemble import (
            GradientBoostingRegressor,
            RandomForestRegressor,
        )
        from sklearn.linear_model import LinearRegression
    except ImportError as exc:
        raise ModelingError(
            "Dépendances ML absentes. Installer avec "
            '`python -m pip install -e ".[ml]"`.'
        ) from exc

    return {
        "linear_regression": LinearRegression(),
        "random_forest": RandomForestRegressor(
            n_estimators=100,
            max_depth=5,
            min_samples_leaf=3,
            random_state=seed,
            n_jobs=1,
        ),
        "gradient_boosting": GradientBoostingRegressor(
            n_estimators=80,
            learning_rate=0.05,
            max_depth=2,
            random_state=seed,
        ),
    }


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as destination:
        json.dump(payload, destination, indent=2, ensure_ascii=False)
        destination.write("\n")


def _git_commit() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Commit Git indisponible pour les métadonnées du run: %s", exc)
        return None
    return result.stdout.strip()


def _git_dirty() -> bool | None:
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("État du dépôt Git indisponible pour les métadonnées: %s", exc)
        return None
    return bool(result.stdout.strip())


def train(
    input_path: Path,
    output_dir: Path,
    seed: int = SEED,
    area_m2: float = 10_000,
    tracking_uri: str | None = None,
    preprocessing_dir: Path = DEFAULT_PREPROCESSING_DIR,
) -> dict[str, object]:
    if not math.isfinite(area_m2) or area_m2 <= 0:
        raise ModelingError("La surface doit être finie et strictement positive.")
    try:
        import joblib
        import scipy
        import sklearn
        from sklearn.pipeline import Pipeline
    except ImportError as exc:
        raise ModelingError(
            "Dépendances ML absentes. Installer avec "
            '`python -m pip install -e ".[ml]"`.'
        ) from exc

    preprocessing_start = time.perf_counter()
    prepared = run_preprocessing(input_path, preprocessing_dir)
    preprocessing_seconds = time.perf_counter() - preprocessing_start
    train_rows = prepared.splits.train
    validation_rows = prepared.splits.validation
    test_rows = prepared.splits.test
    all_rows = (*train_rows, *validation_rows, *test_rows)
    train_x = prepared.X_train
    train_y = prepared.y_train
    validation_x = prepared.X_validation
    validation_y = [float(value) for value in prepared.y_validation]
    persistence_y = _persistence_predictions(validation_rows, all_rows)

    results: dict[str, object] = {"persistence": _scores(validation_y, persistence_y)}
    predictions: dict[str, list[float]] = {"persistence": persistence_y}
    fitted_models: dict[str, Any] = {}
    candidates = _candidate_models(seed)

    output_dir.mkdir(parents=True, exist_ok=True)
    for model_name, model in candidates.items():
        fit_start = time.perf_counter()
        model.fit(train_x, train_y)
        fit_seconds = time.perf_counter() - fit_start
        predict_start = time.perf_counter()
        predicted = [max(0.0, float(value)) for value in model.predict(validation_x)]
        predict_seconds = time.perf_counter() - predict_start
        results[model_name] = {
            **_scores(validation_y, predicted),
            "fit_seconds": fit_seconds,
            "predict_seconds": predict_seconds,
        }
        predictions[model_name] = predicted
        fitted_models[model_name] = model

    selected_name = min(
        candidates,
        key=lambda name: float(results[name]["mae_mm_day"]),
    )
    weather_rows = load_weather_dataset(input_path)
    input_dates = [row["date"] for row in weather_rows]
    counts = {
        "train": len(train_rows),
        "validation": len(validation_rows),
        "test_reserved": len(test_rows),
    }
    feature_schema = [
        {
            "name": name,
            "type": "category" if name == "season" else "number",
            "unit": _feature_unit(name),
        }
        for name in prepared.feature_names
    ]
    metadata: dict[str, object] = {
        "target": TARGET,
        "target_status": "agronomic proxy; not measured field irrigation",
        "proxy": {
            "name": TARGET,
            "type": "agronomic_proxy",
            "version": "TMGROUP-18",
            "unit": "mm/jour",
        },
        "proxy_reference": {
            "mae_mm_day": 0.0,
            "rmse_mm_day": 0.0,
            "note": (
                "Deterministic TMGROUP-18 generator identity check against "
                "validation labels; not a forecast."
            ),
        },
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_schema": feature_schema,
        "feature_generation": {
            "implementation": "TMGROUP-16 weather_features",
            "horizon_days": 1,
            "availability_delay_days": 0,
            "preprocessing_implementation": "TMGROUP-17 temporal_preprocessing",
            "preprocessing_fit": "train partition only",
            "preprocessing_dir": str(preprocessing_dir),
            "preprocessing_seconds": preprocessing_seconds,
        },
        "seed": seed,
        "model_parameters": {
            model_name: model.get_params(deep=False)
            for model_name, model in candidates.items()
        },
        "versions": {
            "scikit_learn": sklearn.__version__,
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "joblib": joblib.__version__,
        },
        "runtime": {"python": platform.python_version()},
        "git_commit": _git_commit(),
        "git_dirty": _git_dirty(),
        "input": {
            "path": str(input_path),
            "origin": prepared.metadata["source_path"],
            "sha256": prepared.metadata["source_sha256"],
            "rows": len(weather_rows),
            "date_start": min(input_dates).isoformat(),
            "date_end": max(input_dates).isoformat(),
        },
        "area_m2": area_m2,
        "preprocessing_metadata": prepared.metadata,
        "splits": {
            "bounds": prepared.metadata["bounds"],
            "rows": counts,
        },
        "sample_count": counts,
        "validation_metrics": results,
        "selected_model": selected_name,
        "evaluation_note": (
            "All scores are errors against the generated proxy only, not "
            "measured field irrigation. The frozen 2025 test split was not "
            "used for fitting or model selection. The agronomic proxy identity "
            "score is a deterministic reference, not a forecast."
        ),
    }

    validation_predictions_path = output_dir / "validation_predictions.csv"
    with validation_predictions_path.open(
        "w", encoding="utf-8", newline=""
    ) as destination:
        writer = csv.writer(destination)
        writer.writerow(
            ["issue_date", "target_date", "actual_proxy_mm_day", *predictions]
        )
        for index, row in enumerate(validation_rows):
            writer.writerow(
                [
                    row["issue_date"].isoformat(),
                    row["target_date"].isoformat(),
                    f"{validation_y[index]:.8f}",
                    *(f"{predictions[name][index]:.8f}" for name in predictions),
                ]
            )

    metrics_path = output_dir / "run_metrics.json"
    _write_json(metrics_path, metadata)
    _write_report(output_dir / "validation_report.md", metadata)

    selected_model_path = output_dir / "selected_model.joblib"
    model_pipeline = Pipeline(
        [
            ("preprocessing", prepared.pipeline),
            ("regressor", fitted_models[selected_name]),
        ]
    )
    joblib.dump(
        {
            "model": model_pipeline,
            "model_name": selected_name,
            "feature_names": list(prepared.feature_names),
            "input_schema": feature_schema,
            "schema_version": FEATURE_SCHEMA_VERSION,
            "target": TARGET,
            "target_status": metadata["target_status"],
            "seed": seed,
            "source_sha256": prepared.metadata["source_sha256"],
        },
        selected_model_path,
    )

    tracking_result = log_training_runs(
        metadata,
        output_dir,
        preprocessing_dir,
        tracking_uri,
    )
    metadata["mlflow"] = tracking_result
    _write_json(metrics_path, metadata)
    _write_report(output_dir / "validation_report.md", metadata)
    return metadata


def _write_report(path: Path, metadata: Mapping[str, object]) -> None:
    metrics = metadata["validation_metrics"]
    row_count = metadata["sample_count"]["validation"]
    lines = [
        "# Validation v2 – cible proxy, pas vérité terrain",
        "",
        f"- Snapshot SHA-256: `{metadata['input']['sha256']}`",
        f"- Dates météo: {metadata['input']['date_start']} à "
        f"{metadata['input']['date_end']}; {metadata['input']['rows']} lignes",
        f"- Lignes: train {metadata['sample_count']['train']}, "
        f"validation {row_count}, test gelé "
        f"{metadata['sample_count']['test_reserved']}",
        f"- Seed: {metadata['seed']}; sélection: MAE minimale sur 2024",
        "- Variables météo: TMGROUP-16; split et transformations train-only: "
        "TMGROUP-17.",
        "- Les métriques mesurent l'erreur face au proxy agronomique généré "
        "uniquement; aucune mesure d'irrigation terrain n'est disponible.",
        "",
        "| Référence / modèle | Lignes validation | MAE (mm/jour) | "
        "RMSE (mm/jour) | Durée fit + prédiction (s) |",
        "|---|---:|---:|---:|---:|",
        (
            "| Générateur agronomique (identité; météo réalisée) | "
            f"{row_count} | 0.000000 | 0.000000 | n/a |"
        ),
    ]
    persistence = metrics["persistence"]
    lines.append(
        "| Persistance J→J+1 | "
        f"{row_count} | {persistence['mae_mm_day']:.6f} | "
        f"{persistence['rmse_mm_day']:.6f} | n/a |"
    )
    for model_name in ("linear_regression", "random_forest", "gradient_boosting"):
        result = metrics[model_name]
        duration = result["fit_seconds"] + result["predict_seconds"]
        lines.append(
            f"| {model_name} | {row_count} | {result['mae_mm_day']:.6f} | "
            f"{result['rmse_mm_day']:.6f} | {duration:.6f} |"
        )
    lines.extend(
        [
            "",
            f"Modèle retenu: `{metadata['selected_model']}`. "
            "L'année 2025 est réservée et n'a pas servi au choix.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def _feature_unit(name: str) -> str:
    if name == "season":
        return "category"
    if name == "month":
        return "calendar_month"
    if name.startswith("day_of_year_"):
        return "normalized"
    if name == "precipitation_sum_mm_7d_sum":
        return "mm/7_days"
    if name.startswith("temperature_mean_c"):
        return "°C"
    if name.startswith("relative_humidity_mean_pct"):
        return "%"
    if name.startswith(("precipitation_sum_mm", "et0_fao_mm")):
        return "mm/day"
    return "unitless"


def predict(
    input_path: Path,
    model_path: Path,
    target_date: date,
    area_m2: float = 10_000,
) -> dict[str, object]:
    if not math.isfinite(area_m2) or area_m2 <= 0:
        raise ModelingError("La surface doit être finie et strictement positive.")
    issue_date = target_date - timedelta(days=1)
    weather_rows = load_weather_dataset(input_path)
    return predict_from_weather_rows(
        weather_rows,
        model_path,
        issue_date,
        weather_source=input_path.stem,
        area_m2=area_m2,
    )


def predict_from_weather_rows(
    weather_rows: Sequence[Mapping[str, object]],
    model_path: Path,
    issue_date: date,
    *,
    weather_source: str,
    area_m2: float = 10_000,
) -> dict[str, object]:
    """Predict J+1 from supplied daily weather rows using the trained artifact."""
    if not math.isfinite(area_m2) or area_m2 <= 0:
        raise ModelingError("La surface doit être finie et strictement positive.")
    try:
        import joblib
    except ImportError as exc:
        raise ModelingError(
            'Dépendance absente; installer avec `python -m pip install -e ".[ml]"`.'
        ) from exc

    artifact = joblib.load(model_path)
    feature_names = tuple(artifact.get("feature_names", ()))
    if (
        artifact.get("schema_version") != FEATURE_SCHEMA_VERSION
        or feature_names != FEATURE_COLUMNS
    ):
        raise ModelingError("Schéma d'entrées du modèle incompatible.")
    if (
        artifact.get("target") != TARGET
        or "proxy" not in str(artifact.get("target_status", "")).lower()
    ):
        raise ModelingError(
            "La cible du modèle chargé n'est pas le proxy d'irrigation attendu."
        )
    if not any(
        date.fromisoformat(str(row["date"])) == issue_date
        for row in weather_rows
    ):
        raise ModelingError(
            f"La météo du jour d'émission {issue_date} est absente du fichier."
        )
    feature_row = next(
        iter(
            build_weather_features(
                weather_rows,
                [issue_date],
                weather_source=weather_source,
                availability_delay_days=0,
            )
        )
    )
    feature_values = {name: feature_row[name] for name in feature_names}
    prediction = float(
        artifact["model"].predict(_raw_feature_matrix([feature_values], feature_names))[
            0
        ]
    )
    prediction = max(0.0, prediction)
    return {
        "date": feature_row["target_date"].isoformat(),
        "model": artifact["model_name"],
        "target": artifact["target"],
        "target_status": artifact["target_status"],
        "unit": "mm/jour",
        "prediction_mm_day": prediction,
        "prediction_l_day": prediction * area_m2,
        "area_m2": area_m2,
        "features": feature_values,
        "issue_date": feature_row["issue_date"].isoformat(),
        "weather_cutoff_date": feature_row["weather_cutoff_date"].isoformat(),
        "horizon_days": feature_row["horizon_days"],
        "missing_feature_count": sum(
            value is None for value in feature_values.values()
        ),
        "features_use_only_weather_before_target_date": True,
    }


def _date_argument(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Date attendue au format AAAA-MM-JJ.") from exc


def _positive_area(value: str) -> float:
    try:
        area = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("La surface doit être numérique.") from exc
    if not math.isfinite(area) or area <= 0:
        raise argparse.ArgumentTypeError("La surface doit être strictement positive.")
    return area


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    train_parser = commands.add_parser("train", help="entraîner et évaluer les modèles")
    train_parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    train_parser.add_argument(
        "--output-dir", type=Path, default=Path("models/irrigation_proxy")
    )
    train_parser.add_argument(
        "--preprocessing-dir", type=Path, default=DEFAULT_PREPROCESSING_DIR
    )
    train_parser.add_argument("--seed", type=int, default=SEED)
    train_parser.add_argument("--area-m2", type=_positive_area, default=10_000)
    train_parser.add_argument("--mlflow-uri")

    predict_parser = commands.add_parser("predict", help="prédire le proxy pour J+1")
    predict_parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    predict_parser.add_argument(
        "--model",
        type=Path,
        default=Path("models/irrigation_proxy/selected_model.joblib"),
    )
    predict_parser.add_argument("--date", type=_date_argument, required=True)
    predict_parser.add_argument("--area-m2", type=_positive_area, default=10_000)

    args = parser.parse_args(argv)
    try:
        if args.command == "train":
            result = train(
                args.input,
                args.output_dir,
                seed=args.seed,
                area_m2=args.area_m2,
                tracking_uri=args.mlflow_uri,
                preprocessing_dir=args.preprocessing_dir,
            )
            print(f"Modèle retenu: {result['selected_model']}")
            print(f"Métriques locales: {args.output_dir / 'run_metrics.json'}")
            print(f"Modèle local: {args.output_dir / 'selected_model.joblib'}")
            tracking = result["mlflow"]
            print(f"Tracking MLflow: {tracking['status']} ({tracking['tracking_uri']})")
            for name, run in tracking["runs"].items():
                if run["run_id"] is not None:
                    print(f"Run MLflow {name}: {run['run_id']}")
                else:
                    print(f"Fallback local {name}: {run['fallback_json']}")
            for name, metrics in result["validation_metrics"].items():
                print(
                    f"{name}: MAE={metrics['mae_mm_day']:.4f}, "
                    f"RMSE={metrics['rmse_mm_day']:.4f} mm/jour, "
                    f"fit={metrics.get('fit_seconds', 0):.4f}s, "
                    f"prédiction={metrics.get('predict_seconds', 0):.4f}s"
                )
        else:
            result = predict(args.input, args.model, args.date, area_m2=args.area_m2)
            print(json.dumps(result, indent=2, ensure_ascii=False))
    except (ModelingError, OSError, TemporalPreprocessingError, ValueError) as exc:
        print(f"Erreur modélisation : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
