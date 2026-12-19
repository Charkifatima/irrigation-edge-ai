import json
import socket
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from sklearn.dummy import DummyRegressor

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from irrigation_edge_ai.edge_api import create_app
from irrigation_edge_ai.edge_model import export_bundle
from irrigation_edge_ai.temporal_preprocessing import (
    FEATURE_SCHEMA_VERSION,
    TARGET_COLUMN,
)
from irrigation_edge_ai.weather_features import FEATURE_COLUMNS


def test_export_and_predict_without_network(tmp_path):
    examples = json.loads(
        Path("docs/edge/examples_j1.json").read_text(encoding="utf-8")
    )
    model = DummyRegressor().fit(np.zeros((2, len(FEATURE_COLUMNS))), [2.0, 4.0])
    bundle = {
        "model": model,
        "feature_names": FEATURE_COLUMNS,
        "schema_version": FEATURE_SCHEMA_VERSION,
        "target": TARGET_COLUMN,
    }
    path = tmp_path / "edge.joblib"
    metadata = {"model_version": "test", "source": "test"}
    report = export_bundle(bundle, metadata, examples, path)
    assert report["max_difference_mm_day"] == 0

    with (
        # Windows asyncio opens a loopback socket while starting TestClient.
        TestClient(create_app(path)) as client,
        patch.object(socket.socket, "connect", side_effect=AssertionError("network")),
    ):
        assert client.get("/health").json()["model_version"] == "test"
        response = client.post("/predict", json=examples[0])
        assert response.status_code == 200
        assert response.json() == {
            **metadata,
            "prediction_mm_day": 3.0,
            "horizon_days": 1,
            "unit": "mm/jour",
        }
        missing = examples[0].copy()
        missing.pop("temperature_mean_c_lag_0d")
        assert client.post("/predict", json=missing).status_code == 422
        incompatible = {**examples[0], "unknown": 1}
        assert client.post("/predict", json=incompatible).status_code == 422
        invalid = {**examples[0], "relative_humidity_mean_pct_lag_0d": 101}
        assert client.post("/predict", json=invalid).status_code == 422

    bundle["feature_names"] = tuple(reversed(FEATURE_COLUMNS))
    with pytest.raises(ValueError, match="incompatible"):
        export_bundle(bundle, metadata, examples, path)


def test_model_absent_or_incompatible(tmp_path):
    path = tmp_path / "edge.joblib"
    with TestClient(create_app(path)) as client:
        assert client.get("/health").status_code == 503
        assert client.post("/predict", json={}).status_code == 503
    path.write_text("incorrect", encoding="utf-8")
    with TestClient(create_app(path)) as client:
        assert client.get("/health").status_code == 503


@pytest.mark.parametrize(
    "metadata",
    [{"source": "test"}, {"model_version": "test"}],
)
def test_export_requires_health_metadata(tmp_path, metadata):
    examples = json.loads(
        Path("docs/edge/examples_j1.json").read_text(encoding="utf-8")
    )
    model = DummyRegressor().fit(np.zeros((2, len(FEATURE_COLUMNS))), [2.0, 4.0])
    bundle = {
        "model": model,
        "feature_names": FEATURE_COLUMNS,
        "schema_version": FEATURE_SCHEMA_VERSION,
        "target": TARGET_COLUMN,
    }
    path = tmp_path / "edge.joblib"

    with pytest.raises(ValueError, match="model_version et source"):
        export_bundle(bundle, metadata, examples, path)

    assert not path.exists()
