"""Serve predictions on the local CPU from an already packaged pipeline."""

import logging
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

from .edge_model import load_bundle, predict, validate_features

logger = logging.getLogger(__name__)


def create_app(bundle_path: Path | None = None) -> FastAPI:
    path = bundle_path or Path(os.environ.get("IRRIGATION_EDGE_MODEL", "models/edge.joblib"))
    app = FastAPI(title="Irrigation Edge AI")
    try:
        bundle = load_bundle(path)
    except Exception:
        logger.exception("Impossible de charger l'export local %s", path)
        bundle = None

    @app.get("/health")
    def health() -> dict[str, str]:
        if bundle is None:
            raise HTTPException(503, "Modèle local absent ou incompatible.")
        return {"status": "ready", "model_version": bundle["metadata"]["model_version"]}

    @app.post("/predict")
    def forecast(features: dict[str, Any]) -> dict[str, Any]:
        if bundle is None:
            raise HTTPException(503, "Modèle local absent ou incompatible.")
        try:
            validate_features(features)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            return predict(bundle, features)
        except Exception as exc:
            logger.exception("Erreur d'inférence locale.")
            raise HTTPException(500, "La prédiction locale a échoué.") from exc

    return app
