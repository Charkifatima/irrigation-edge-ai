"""Package a trusted sklearn pipeline once and load it locally for inference."""

import argparse
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import sklearn

from .modeling import _raw_feature_matrix
from .temporal_preprocessing import FEATURE_SCHEMA_VERSION, TARGET_COLUMN
from .weather_features import FEATURE_COLUMNS

UNIT = "mm/jour"
SEASONS = {"hiver", "printemps", "été", "automne"}
SEASON_FEATURE = "season"


def validate_features(features: dict[str, Any]) -> None:
    missing = sorted(set(FEATURE_COLUMNS) - features.keys())
    extra = sorted(features.keys() - set(FEATURE_COLUMNS))
    if missing or extra:
        raise ValueError(f"Variables manquantes {missing}, variables inconnues {extra}.")
    for name, value in features.items():
        if name == SEASON_FEATURE:
            if not isinstance(value, str) or value not in SEASONS:
                raise ValueError("season doit être une saison reconnue.")
            continue
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name} doit être un nombre fini.")
        if name == "month" and (value != int(value) or not 1 <= value <= 12):
            raise ValueError("month doit être un entier entre 1 et 12.")
        if name.startswith("day_of_year_") and not -1 <= value <= 1:
            raise ValueError(f"{name} doit être entre -1 et 1.")
        if name.startswith("relative_humidity_") and not 0 <= value <= 100:
            raise ValueError(f"{name} doit être entre 0 et 100 %.")
        if name.startswith(("precipitation_", "et0_")) and value < 0:
            raise ValueError(f"{name} doit être positif ou nul.")


def _check_schema(bundle: dict[str, Any]) -> None:
    if (
        bundle.get("schema_version") != FEATURE_SCHEMA_VERSION
        or tuple(bundle.get("feature_names", ())) != FEATURE_COLUMNS
        or bundle.get("target") != TARGET_COLUMN
        or not callable(getattr(bundle.get("model"), "predict", None))
    ):
        raise ValueError("Pipeline ou schéma de variables incompatible.")


def load_bundle(path: Path) -> dict[str, Any]:
    bundle = joblib.load(path)
    _check_schema(bundle)
    if (
        bundle.get("bundle_version") != 1
        or bundle.get("sklearn_version") != sklearn.__version__
    ):
        raise ValueError("Export incompatible avec la version locale de scikit-learn.")
    metadata = bundle.get("metadata")
    if (
        not isinstance(metadata, dict)
        or not isinstance(metadata.get("model_version"), str)
        or not metadata["model_version"].strip()
        or not isinstance(metadata.get("source"), str)
        or not metadata["source"].strip()
    ):
        raise ValueError(
            "Métadonnées d'export incomplètes: model_version et source sont requis."
        )
    return bundle


def _predict(model: Any, features: dict[str, Any]) -> float:
    result = float(model.predict(_raw_feature_matrix([features], FEATURE_COLUMNS))[0])
    if not math.isfinite(result):
        raise ValueError("Le modèle a produit une valeur non finie.")
    return result


def predict(bundle: dict[str, Any], features: dict[str, Any]) -> dict[str, Any]:
    validate_features(features)
    value = _predict(bundle["model"], features)
    return {
        **bundle["metadata"],
        "prediction_mm_day": max(0.0, value),
        "unit": UNIT,
        "horizon_days": 1,
    }


def export_bundle(
    bundle: dict[str, Any],
    metadata: dict[str, Any],
    probes: list[dict[str, Any]],
    output: Path,
) -> dict[str, Any]:
    _check_schema(bundle)
    if not probes:
        raise ValueError("Au moins un exemple de vérification est requis.")
    exported = {
        **bundle,
        "bundle_version": 1,
        "metadata": metadata,
        "sklearn_version": sklearn.__version__,
    }
    expected = []
    for features in probes:
        validate_features(features)
        expected.append(_predict(bundle["model"], features))
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        temporary = Path(temp) / "bundle.joblib"
        joblib.dump(exported, temporary)
        loaded = load_bundle(temporary)
        actual = [_predict(loaded["model"], features) for features in probes]
        np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-10)
        os.replace(temporary, output)
    return {
        **metadata,
        "parity_examples": len(probes),
        "max_difference_mm_day": max(abs(a - b) for a, b in zip(actual, expected)),
        "size_bytes": output.stat().st_size,
        "sklearn_version": sklearn.__version__,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--training-model", type=Path)
    source.add_argument("--registry-model")
    parser.add_argument("--probes", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.training_model:
        bundle = joblib.load(args.training_model)
        metadata = {
            "algorithm": bundle["model_name"],
            "model_version": "local-" + bundle["source_sha256"][:12] + f"-{bundle['seed']}",
            "source": "local_training",
            "target_status": bundle["target_status"],
        }
    else:
        from .model_registry import load_champion

        champion = load_champion(registered_model_name=args.registry_model)
        bundle = {
            "model": champion.model,
            "feature_names": champion.feature_names,
            "schema_version": FEATURE_SCHEMA_VERSION,
            "target": champion.target,
        }
        metadata = {
            "algorithm": champion.algorithm,
            "model_version": champion.version,
            "registered_model": champion.model_name,
            "source_training_run_id": champion.source_training_run_id,
            "source": "mlflow_registry",
            "target_status": champion.target_status,
        }
    probes = json.loads(args.probes.read_text(encoding="utf-8"))
    print(json.dumps(export_bundle(bundle, metadata, probes, args.output), indent=2))


if __name__ == "__main__":
    main()
