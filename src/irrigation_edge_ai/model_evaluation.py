"""Final frozen-test evaluation for the TMGROUP-19 selected proxy model."""

from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import date
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import joblib
import numpy as np

from .temporal_preprocessing import (
    TARGET_COLUMN,
    TemporalPreprocessingError,
    build_examples,
    load_weather_dataset,
    run_preprocessing,
)


DEFAULT_INPUT = Path("datasets/tmg14/weather_2021_2025.csv")
DEFAULT_MODEL = Path("models/irrigation_proxy/selected_model.joblib")
DEFAULT_METRICS = Path("models/irrigation_proxy/run_metrics.json")
DEFAULT_OUTPUT = Path("reports/tmg20")


class EvaluationError(ValueError):
    """Invalid or inconsistent model evaluation input."""


def regression_metrics(
    actual: Sequence[float],
    predicted: Sequence[float],
) -> dict[str, float]:
    if not actual or len(actual) != len(predicted):
        raise EvaluationError(
            "Les séries réelles et prédites doivent être non vides et alignées."
        )
    errors = [prediction - target for target, prediction in zip(actual, predicted)]
    count = len(errors)
    mae = sum(abs(error) for error in errors) / count
    rmse = math.sqrt(sum(error * error for error in errors) / count)
    bias = sum(errors) / count
    return {
        "mae_mm_day": mae,
        "rmse_mm_day": rmse,
        "bias_mm_day": bias,
        "n": count,
    }


def proxy_persistence_predictions(
    test_rows: Sequence[Mapping[str, object]],
    all_rows: Sequence[Mapping[str, object]],
) -> list[float]:
    proxy_by_target_date = {
        row["target_date"]: float(row[TARGET_COLUMN]) for row in all_rows
    }
    predictions = []
    for row in test_rows:
        issue_date = row["issue_date"]
        try:
            predictions.append(proxy_by_target_date[issue_date])
        except KeyError as exc:
            raise EvaluationError(
                "Aucune observation de persistance disponible pour la date "
                f"d'émission {issue_date}."
            ) from exc
    return predictions


def _raw_matrix(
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


def _month_key(issue_date: date) -> str:
    return issue_date.strftime("%Y-%m")


def _season_key(row: Mapping[str, object]) -> str:
    return str(row["season"])


def _group_metrics(
    actual: Sequence[float],
    predicted: Sequence[float],
    keys: Iterable[str],
) -> dict[str, dict[str, float]]:
    grouped: dict[str, list[tuple[float, float]]] = {}
    for target, prediction, key in zip(actual, predicted, keys):
        grouped.setdefault(key, []).append((target, prediction))
    return {
        key: regression_metrics(
            [target for target, _ in values],
            [prediction for _, prediction in values],
        )
        for key, values in sorted(grouped.items())
    }


def _precipitation_group(row: Mapping[str, object]) -> str:
    value = row.get("precipitation_sum_mm_lag_0d")
    if value is None:
        return "missing"
    value = float(value)
    if value == 0:
        return "0 mm/day"
    if value <= 5:
        return "0-5 mm/day"
    return ">5 mm/day"


def _et0_group(row: Mapping[str, object]) -> str:
    value = row.get("et0_fao_mm_lag_0d")
    if value is None:
        return "missing"
    value = float(value)
    if value < 3:
        return "<3 mm/day"
    if value <= 6:
        return "3-6 mm/day"
    return ">6 mm/day"


def evaluate_test(
    input_path: Path,
    model_path: Path,
    run_metrics_path: Path,
    output_dir: Path,
    preprocessing_dir: Path,
) -> dict[str, object]:
    if not run_metrics_path.exists():
        raise EvaluationError(f"Artefact de sélection absent : {run_metrics_path}")

    run_metadata = json.loads(run_metrics_path.read_text(encoding="utf-8"))
    selected_name = run_metadata.get("selected_model")
    if not selected_name:
        raise EvaluationError("Le run TMGROUP-19 ne contient pas selected_model.")

    prepared = run_preprocessing(input_path, preprocessing_dir)
    test_rows = prepared.splits.test
    if not test_rows:
        raise EvaluationError("Le split test 2025 est vide.")

    persistence_history = build_examples(load_weather_dataset(input_path))
    feature_names = prepared.feature_names
    actual = [float(row[TARGET_COLUMN]) for row in test_rows]

    artifact = joblib.load(model_path)
    if artifact.get("model_name") != selected_name:
        raise EvaluationError(
            "Le modèle chargé ne correspond pas au modèle retenu sur validation."
        )
    if tuple(artifact.get("feature_names", ())) != feature_names:
        raise EvaluationError("Schéma d'entrées incompatible avec TMGROUP-17.")

    test_matrix = _raw_matrix(test_rows, feature_names)
    selected_prediction = [
        max(0.0, float(value)) for value in artifact["model"].predict(test_matrix)
    ]
    persistence_prediction = proxy_persistence_predictions(
        test_rows, persistence_history
    )

    selected_metrics = regression_metrics(actual, selected_prediction)
    persistence_metrics = regression_metrics(actual, persistence_prediction)
    proxy_identity_metrics = {
        "mae_mm_day": 0.0,
        "rmse_mm_day": 0.0,
        "bias_mm_day": 0.0,
        "n": len(actual),
    }

    extremes = []
    for row, target, prediction in zip(test_rows, actual, selected_prediction):
        error = prediction - target
        extremes.append(
            {
                "issue_date": row["issue_date"].isoformat(),
                "target_date": row["target_date"].isoformat(),
                "actual_mm_day": target,
                "predicted_mm_day": prediction,
                "error_mm_day": error,
                "absolute_error_mm_day": abs(error),
                "season": str(row["season"]),
                "precipitation_mm_day": (
                    None
                    if row.get("precipitation_sum_mm_lag_0d") is None
                    else float(row["precipitation_sum_mm_lag_0d"])
                ),
                "et0_mm_day": (
                    None
                    if row.get("et0_fao_mm_lag_0d") is None
                    else float(row["et0_fao_mm_lag_0d"])
                ),
            }
        )
    extremes.sort(key=lambda row: row["absolute_error_mm_day"], reverse=True)

    report = {
        "ticket": "TMGROUP-20",
        "status": "test final 2025, score uniquement après sélection 2024",
        "selected_model": selected_name,
        "validation_selected_from": run_metrics_path.as_posix(),
        "validation_metrics": run_metadata["validation_metrics"],
        "target": {
            "name": TARGET_COLUMN,
            "status": "agronomic proxy; not measured field irrigation",
            "unit": "mm/jour",
            "culture": "tomate démonstrative",
            "parcelle": "point ERA5 unique Aït Melloul",
        },
        "dataset": {
            "input": input_path.as_posix(),
            "sha256": prepared.metadata["source_sha256"],
            "rows_total": sum(
                int(value) for value in prepared.metadata["partition_counts"].values()
            ),
            "rows_test": len(test_rows),
            "test_bounds": prepared.metadata["bounds"]["test"],
        },
        "test_metrics": {
            "selected_model": selected_metrics,
            "persistence": persistence_metrics,
            "deterministic_agronomic_proxy_identity": proxy_identity_metrics,
        },
        "by_month": _group_metrics(
            actual,
            selected_prediction,
            [_month_key(row["issue_date"]) for row in test_rows],
        ),
        "by_season": _group_metrics(
            actual,
            selected_prediction,
            [_season_key(row) for row in test_rows],
        ),
        "by_precipitation": _group_metrics(
            actual,
            selected_prediction,
            [_precipitation_group(row) for row in test_rows],
        ),
        "by_et0": _group_metrics(
            actual,
            selected_prediction,
            [_et0_group(row) for row in test_rows],
        ),
        "extreme_errors": extremes[:20],
        "limits": [
            "La cible est un proxy TMGROUP-18, pas une mesure d’irrigation terrain.",
            "Le jeu représente un seul point météo ERA5 et une saison tomate démonstrative.",
            "Il n’y a aucune parcelle ou culture réelle indépendante pour mesurer la précision.",
            "La disponibilité météo est hypothétique avec availability_delay_days=0.",
            "2025 est utilisé une seule fois après la sélection figée sur 2024.",
            "Les jours hors saison peuvent contribuer à une cible proxy égale à zéro.",
        ],
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = output_dir / "test_evaluation.json"
    metrics_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    predictions_path = output_dir / "test_predictions.csv"
    with predictions_path.open("w", encoding="utf-8", newline="") as destination:
        writer = csv.writer(destination, lineterminator="\n")
        writer.writerow(
            [
                "issue_date",
                "target_date",
                "actual_proxy_mm_day",
                "selected_prediction_mm_day",
                "persistence_prediction_mm_day",
                "selected_error_mm_day",
            ]
        )
        for row, target, prediction, persistence in zip(
            test_rows,
            actual,
            selected_prediction,
            persistence_prediction,
        ):
            writer.writerow(
                [
                    row["issue_date"].isoformat(),
                    row["target_date"].isoformat(),
                    f"{target:.8f}",
                    f"{prediction:.8f}",
                    f"{persistence:.8f}",
                    f"{prediction - target:.8f}",
                ]
            )

    _write_markdown(output_dir / "test_evaluation.md", report)
    return report


def _write_markdown(path: Path, report: Mapping[str, object]) -> None:
    metrics = report["test_metrics"]
    target = report["target"]
    dataset = report["dataset"]
    lines = [
        "# TMGROUP-20 — Évaluation finale sur test 2025",
        "",
        "**Cette évaluation porte sur un proxy agronomique, pas sur des mesures terrain.**",
        "",
        f"- Modèle retenu sur validation: `{report['selected_model']}`",
        f"- Période test: {dataset['test_bounds'][0]} à {dataset['test_bounds'][1]}",
        f"- Lignes test: {dataset['rows_test']}",
        f"- Cible: `{target['name']}` ({target['status']})",
        f"- Culture: {target['culture']}; {target['parcelle']}",
        f"- Snapshot SHA-256: `{dataset['sha256']}`",
        "",
        "| Référence / modèle | MAE (mm/jour) | RMSE (mm/jour) | Biais (mm/jour) | Lignes |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, label in (
        ("selected_model", str(report["selected_model"])),
        ("persistence", "Persistance J→J+1"),
        ("deterministic_agronomic_proxy_identity", "Proxy déterministe (identité)"),
    ):
        result = metrics[name]
        lines.append(
            f"| {label} | {result['mae_mm_day']:.6f} | "
            f"{result['rmse_mm_day']:.6f} | "
            f"{result['bias_mm_day']:.6f} | {result['n']} |"
        )

    lines.extend(
        [
            "",
            "## Erreurs par mois",
            "",
            "| Mois | MAE | RMSE | Biais | Lignes |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for key, result in report["by_month"].items():
        lines.append(
            f"| {key} | {result['mae_mm_day']:.6f} | "
            f"{result['rmse_mm_day']:.6f} | "
            f"{result['bias_mm_day']:.6f} | {result['n']} |"
        )

    lines.extend(
        [
            "",
            "## Erreurs par saison",
            "",
            "| Saison | MAE | RMSE | Biais | Lignes |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for key, result in report["by_season"].items():
        lines.append(
            f"| {key} | {result['mae_mm_day']:.6f} | "
            f"{result['rmse_mm_day']:.6f} | "
            f"{result['bias_mm_day']:.6f} | {result['n']} |"
        )

    lines.extend(
        [
            "",
            "## 20 erreurs absolues les plus fortes",
            "",
            "| Date cible | Réel | Prédit | Erreur |",
            "|---|---:|---:|---:|",
        ]
    )
    for row in report["extreme_errors"]:
        lines.append(
            f"| {row['target_date']} | {row['actual_mm_day']:.6f} | "
            f"{row['predicted_mm_day']:.6f} | "
            f"{row['error_mm_day']:.6f} |"
        )

    lines.extend(["", "## Limites", ""])
    for limit in report["limits"]:
        lines.append(f"- {limit}")
    lines.extend(
        [
            "",
            "Les fichiers détaillés sont `test_predictions.csv` et "
            "`test_evaluation.json`.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    evaluate_parser = commands.add_parser(
        "evaluate",
        help="évaluer une seule fois le modèle retenu sur le test 2025",
    )
    evaluate_parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    evaluate_parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    evaluate_parser.add_argument(
        "--run-metrics",
        type=Path,
        default=DEFAULT_METRICS,
    )
    evaluate_parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT,
    )
    evaluate_parser.add_argument(
        "--preprocessing-dir",
        type=Path,
        default=Path("data/processed/tmg17"),
    )
    args = parser.parse_args(argv)
    if args.command is None:
        input_path = DEFAULT_INPUT
        model_path = DEFAULT_MODEL
        run_metrics_path = DEFAULT_METRICS
        output_dir = DEFAULT_OUTPUT
        preprocessing_dir = Path("data/processed/tmg17")
    else:
        input_path = args.input
        model_path = args.model
        run_metrics_path = args.run_metrics
        output_dir = args.output_dir
        preprocessing_dir = args.preprocessing_dir
    try:
        report = evaluate_test(
            input_path,
            model_path,
            run_metrics_path,
            output_dir,
            preprocessing_dir,
        )
        selected = report["test_metrics"]["selected_model"]
        print(
            f"{report['selected_model']}: MAE={selected['mae_mm_day']:.6f}, "
            f"RMSE={selected['rmse_mm_day']:.6f}, "
            f"biais={selected['bias_mm_day']:.6f} mm/jour"
        )
        print(f"Rapport: {output_dir / 'test_evaluation.md'}")
        print(f"JSON: {output_dir / 'test_evaluation.json'}")
    except (
        EvaluationError,
        OSError,
        TemporalPreprocessingError,
        json.JSONDecodeError,
    ) as exc:
        print(f"Erreur d'évaluation : {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
