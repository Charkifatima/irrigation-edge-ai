#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DATASET="datasets/tmg14/weather_2021_2025.csv"
MODEL_DIR="models/irrigation_proxy"
EDGE_MODEL="models/edge.joblib"
TRACKING_URI="${MLFLOW_TRACKING_URI:-http://127.0.0.1:5001}"
AIRFLOW_ISSUE_DATE="${AIRFLOW_ISSUE_DATE:-2025-11-12}"
PYTHON="${PYTHON:-}"
API_PID=""
DASHBOARD_PID=""
CONSUMER_PID=""
WORK_DIR=""
DEMO_CONSUMER_GROUP="weather-etl-tmg26-demo-v1"

fail() {
    printf 'ÉCHEC : %s\n' "$*" >&2
    exit 1
}

step() {
    printf '\n==> %s\n' "$*"
}

run_timeout() {
    local seconds="$1"
    shift
    timeout --signal=TERM --kill-after=10s "$seconds" "$@"
}

start_consumer() {
    local message_count="$1"
    local log_path="$2"
    run_timeout 240s docker compose --profile data-pipeline run --rm -T dev \
        python -m irrigation_edge_ai.weather_consumer \
        --group-id "$DEMO_CONSUMER_GROUP" \
        --auto-offset-reset latest \
        --max-messages "$message_count" >"$log_path" 2>&1 &
    CONSUMER_PID=$!

    for _ in $(seq 1 30); do
        kill -0 "$CONSUMER_PID" 2>/dev/null \
            || fail "Le consumer Kafka de démonstration s'est arrêté."
        local group_state
        group_state="$(
            run_timeout 15s docker compose --profile data-pipeline exec -T kafka \
                /opt/kafka/bin/kafka-consumer-groups.sh \
                --bootstrap-server localhost:9092 \
                --describe --group "$DEMO_CONSUMER_GROUP" --state 2>/dev/null || true
        )"
        if grep -F "$DEMO_CONSUMER_GROUP" <<<"$group_state" | grep -q "Stable"; then
            return
        fi
        sleep 1
    done
    fail "Le consumer Kafka n'a pas rejoint le groupe dans le délai imparti."
}

wait_consumer() {
    local log_path="$1"
    if ! wait "$CONSUMER_PID"; then
        CONSUMER_PID=""
        cat "$log_path" >&2
        fail "Le consumer Kafka de démonstration a échoué."
    fi
    CONSUMER_PID=""
    cat "$log_path"
}

cleanup() {
    local exit_code=$?
    if [[ -n "$CONSUMER_PID" ]]; then
        kill "$CONSUMER_PID" 2>/dev/null || true
        wait "$CONSUMER_PID" 2>/dev/null || true
    fi
    if [[ -n "$DASHBOARD_PID" ]]; then
        kill "$DASHBOARD_PID" 2>/dev/null || true
        wait "$DASHBOARD_PID" 2>/dev/null || true
    fi
    if [[ -n "$API_PID" ]]; then
        kill "$API_PID" 2>/dev/null || true
        wait "$API_PID" 2>/dev/null || true
    fi
    if [[ -n "$WORK_DIR" && -d "$WORK_DIR" ]]; then
        rm -rf -- "$WORK_DIR"
    fi
    exit "$exit_code"
}
trap cleanup EXIT

for command in docker curl timeout free awk; do
    command -v "$command" >/dev/null 2>&1 || fail "Prérequis absent : $command"
done

if [[ -z "$PYTHON" ]]; then
    if [[ -x ".venv/bin/python" ]]; then
        PYTHON="$ROOT_DIR/.venv/bin/python"
    else
        PYTHON="$(command -v python3 || true)"
    fi
fi
[[ -n "$PYTHON" && -x "$PYTHON" ]] || fail "Python 3.11+ est requis."
"$PYTHON" -c 'import sys; sys.version_info >= (3, 11) or sys.exit("Python 3.11+ est requis.")'
if [[ -z "${POSTGRES_HOST_PORT:-}" ]]; then
    POSTGRES_HOST_PORT="$("$PYTHON" -c \
        'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
fi
export POSTGRES_HOST_PORT

[[ -r "$DATASET" ]] || fail "Dataset historique absent : $DATASET"
[[ -r "$MODEL_DIR/selected_model.joblib" && -r "$MODEL_DIR/run_metrics.json" ]] \
    || fail "Artefacts ML locaux absents. Voir docs/irrigation-reference/06_modeling_v1.md."
run_timeout 15s docker info >/dev/null 2>&1 \
    || fail "Le daemon Docker n'est pas accessible."
available_memory="$(LANG=C free -m | awk 'NR == 2 { print $7 }')"
[[ "$available_memory" =~ ^[0-9]+$ ]] \
    || fail "Impossible de déterminer la mémoire disponible avec free."
(( available_memory >= 1400 )) \
    || fail "Au moins 1400 MiB de mémoire disponible sont requis; mesuré ${available_memory} MiB."
docker image inspect irrigation-edge-ai:dev >/dev/null 2>&1 \
    || fail "Image irrigation-edge-ai:dev absente ; construisez-la avec docker compose build dev."
docker image inspect apache/airflow:2.10.5-python3.11 >/dev/null 2>&1 \
    || fail "Image Airflow absente ; récupérez-la avec docker compose --profile airflow pull airflow."
if ! docker compose --profile data-pipeline config --format json |
    "$PYTHON" -c \
        'import json,sys; config=json.load(sys.stdin); password=config["services"]["dev"]["environment"].get("POSTGRES_PASSWORD"); sys.exit(0 if isinstance(password, str) and password else 1)'
then
    fail "POSTGRES_PASSWORD absent de la configuration Compose. Configurez le mot de passe existant dans .env sans le partager."
fi

for python_module in pandas sklearn joblib mlflow fastapi uvicorn streamlit; do
    "$PYTHON" -c "import $python_module" >/dev/null 2>&1 \
        || fail "Module Python absent ($python_module) ; installez les extras du projet selon le README."
done

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/irrigation-tmg26.XXXXXX")"
printf 'Répertoire temporaire : %s\n' "$WORK_DIR"

step "Validation du dataset historique Open-Meteo / ERA5 2021–2025"
run_timeout 30s "$PYTHON" scripts/validate_tmg14.py

step "Vérification MLflow Tracking, des runs et des artefacts"
run_timeout 30s curl --fail --silent --show-error "$TRACKING_URI/health"
printf '\n'
run_timeout 45s env MLFLOW_TRACKING_URI="$TRACKING_URI" \
    "$PYTHON" - "$MODEL_DIR/run_metrics.json" \
    "$MODEL_DIR/selected_model.joblib" "$WORK_DIR" <<'PY'
import hashlib
import json
import os
import sys
from pathlib import Path

import joblib
from mlflow import MlflowClient

metrics_path, model_path, work_dir = map(Path, sys.argv[1:])
metadata = json.loads(metrics_path.read_text(encoding="utf-8"))
tracking_uri = os.environ["MLFLOW_TRACKING_URI"]
client = MlflowClient(tracking_uri=tracking_uri)
experiment = client.get_experiment_by_name(metadata["mlflow"]["experiment_name"])
if experiment is None:
    raise SystemExit("Expérience MLflow absente.")

local_model = joblib.load(model_path)
dataset_sha = hashlib.sha256(Path(metadata["input"]["path"]).read_bytes()).hexdigest()
if dataset_sha != metadata["input"]["sha256"]:
    raise SystemExit("Le SHA-256 du dataset diffère des métadonnées du modèle.")

for name, entry in metadata["mlflow"]["runs"].items():
    run = client.get_run(entry["run_id"])
    if run.info.status != "FINISHED":
        raise SystemExit(f"Run MLflow {name} non terminé : {run.info.status}")
    if run.data.params.get("dataset_sha256") != dataset_sha:
        raise SystemExit(f"Run MLflow {name} lié à un autre dataset.")
    if run.data.params.get("algorithm") != name:
        raise SystemExit(f"Algorithme incohérent dans le run {name}.")
    print(
        f"{name}: FINISHED, run_id={run.info.run_id}, "
        f"MAE={run.data.metrics['mae_mm_day']:.6f}, "
        f"RMSE={run.data.metrics['rmse_mm_day']:.6f} mm/jour"
    )
    artifact_paths = {item.path for item in client.list_artifacts(run.info.run_id)}
    if not {"reports", "preprocessing"}.issubset(artifact_paths):
        raise SystemExit(f"Artefacts incomplets pour le run {name}.")

selected_name = metadata["selected_model"]
selected_run = metadata["mlflow"]["runs"][selected_name]["run_id"]
artifact_path = client.download_artifacts(
    selected_run, "model/selected_model.joblib", str(work_dir)
)
tracked_model = joblib.load(artifact_path)
if (
    tracked_model["model_name"] != local_model["model_name"]
    or tracked_model["source_sha256"] != local_model["source_sha256"]
    or tracked_model["seed"] != local_model["seed"]
):
    raise SystemExit("Le modèle MLflow sélectionné diffère de l'artefact local.")
print(
    f"Expérience: {experiment.name} (id={experiment.experiment_id}); "
    f"modèle retenu={selected_name}; modèle local et artefact MLflow cohérents."
)
for model in client.search_registered_models():
    versions = client.search_model_versions(f"name='{model.name}'")
    if versions:
        summaries = ", ".join(
            f"v{version.version}:{version.status}" for version in versions
        )
        print(f"Registry expérimental {model.name}: {summaries}")
PY

step "Rejeu de 20 observations historiques dans Kafka et PostgreSQL"
"$PYTHON" - "$DATASET" "$WORK_DIR" <<'PY'
import csv
import hashlib
import json
import sys
from pathlib import Path

dataset, work_dir = map(Path, sys.argv[1:])
rows = []
with dataset.open(newline="", encoding="utf-8-sig") as source:
    reader = csv.DictReader(source)
    fieldnames = reader.fieldnames
    required = {
        "date", "temperature_mean_c", "temperature_max_c",
        "temperature_min_c", "precipitation_sum_mm", "wind_speed_max_kmh",
        "shortwave_radiation_sum_mj_m2", "et0_fao_mm",
        "relative_humidity_mean_pct", "relative_humidity_hours_missing",
        "missing_variables",
    }
    if fieldnames is None or not required.issubset(fieldnames):
        raise SystemExit("Colonnes météo obligatoires absentes du dataset.")
    for row in reader:
        if len(rows) == 20:
            break
        if row["missing_variables"]:
            raise SystemExit(f"Observation incomplète : {row['date']}")
        rows.append(row)
if len(rows) < 20 or len({row["date"] for row in rows}) != 20:
    raise SystemExit("Le dataset ne fournit pas 20 dates météo uniques.")

cache = work_dir / "historical-replay"
cache.mkdir()
with (cache / "weather.csv").open("w", newline="", encoding="utf-8") as destination:
    writer = csv.DictWriter(destination, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)

metadata = {
    "source": "Open-Meteo Historical Weather API",
    "model": "ERA5",
    "requested_coordinates": {"latitude": 30.3342, "longitude": -9.4972},
    "returned_coordinates": {"latitude": 30.25, "longitude": -9.5},
    "timezone": "Africa/Casablanca",
    "data_type": "gridded weather reanalysis, not parcel-level observations",
    "dataset_path": str(dataset),
    "dataset_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
    "units": {
        "temperature_mean_c": "°C",
        "temperature_max_c": "°C",
        "temperature_min_c": "°C",
        "precipitation_sum_mm": "mm",
        "wind_speed_max_kmh": "km/h",
        "shortwave_radiation_sum_mj_m2": "MJ/m²",
        "et0_fao_mm": "mm",
        "relative_humidity_mean_pct": "%",
        "relative_humidity_hours_missing": "hours",
    },
}
(cache / "metadata.json").write_text(
    json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
)
print(
    f"20 lignes copiées sans altération depuis {dataset}; "
    f"{rows[0]['date']} → {rows[-1]['date']}; "
    f"SHA-256={metadata['dataset_sha256']}"
)
PY

run_timeout 180s docker compose --profile data-pipeline up -d --wait --wait-timeout 120 kafka postgres
run_timeout 90s docker compose --profile data-pipeline run --rm -T dev alembic upgrade head
for topic in raw_data processed_data anomalies; do
    run_timeout 20s docker compose --profile data-pipeline exec -T kafka \
        /opt/kafka/bin/kafka-topics.sh \
        --bootstrap-server localhost:9092 \
        --create --if-not-exists --topic "$topic" --partitions 1 --replication-factor 1
done

start_consumer 20 "$WORK_DIR/consume-first.log"
run_timeout 60s docker compose --profile data-pipeline run --rm -T \
    -v "$WORK_DIR/historical-replay:/app/demo-cache:ro" dev \
    python -m irrigation_edge_ai.weather_producer \
    --csv /app/demo-cache/weather.csv --interval 0
wait_consumer "$WORK_DIR/consume-first.log"

step "Rejeu idempotent des mêmes 20 événements"
start_consumer 20 "$WORK_DIR/consume-replay.log"
run_timeout 60s docker compose --profile data-pipeline run --rm -T \
    -v "$WORK_DIR/historical-replay:/app/demo-cache:ro" dev \
    python -m irrigation_edge_ai.weather_producer \
    --csv /app/demo-cache/weather.csv --interval 0
wait_consumer "$WORK_DIR/consume-replay.log"
database_counts="$(
    run_timeout 15s docker compose --profile data-pipeline exec -T postgres sh -lc \
        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT COUNT(*), COUNT(DISTINCT event_id) FROM weather_measurements WHERE latitude = 30.3342 AND longitude = -9.4972 AND observation_date BETWEEN DATE '\''2021-01-01'\'' AND DATE '\''2021-01-20'\'';"'
)"
[[ "$database_counts" == "20|20" ]] \
    || fail "PostgreSQL doit contenir 20 observations uniques pour le lot de démonstration; reçu $database_counts."
printf 'PostgreSQL: total=20, event_id distincts=20 après deux rejeux.\n'

step "Détection et traçabilité d'un événement invalide de démonstration"
anomaly_marker="TMGROUP-26-invalid-demo"
run_timeout 20s docker compose --profile data-pipeline exec -T kafka \
    /opt/kafka/bin/kafka-console-consumer.sh \
    --bootstrap-server localhost:9092 --topic anomalies \
    --from-beginning --timeout-ms 5000 >"$WORK_DIR/anomalies.jsonl" 2>/dev/null || true
if ! grep -qF "$anomaly_marker" "$WORK_DIR/anomalies.jsonl"; then
    start_consumer 1 "$WORK_DIR/consume-anomaly.log"
    docker compose --profile data-pipeline run --rm -T dev python - "$anomaly_marker" <<'PY'
import json
import sys
from kafka import KafkaProducer

marker = sys.argv[1]
producer = KafkaProducer(
    bootstrap_servers="kafka:9092",
    key_serializer=lambda value: value.encode(),
    value_serializer=lambda value: json.dumps(value).encode(),
    acks="all",
)
try:
    producer.send(
        "raw_data",
        key=marker,
        value={
            "event_id": marker,
            "event_type": "tmg26_invalid_demo",
            "schema_version": 1,
            "demo_marker": marker,
        },
    ).get(timeout=15)
    producer.flush()
finally:
    producer.close()
print(f"Événement invalide identifié publié : {marker}")
PY
    wait_consumer "$WORK_DIR/consume-anomaly.log"
fi
run_timeout 20s docker compose --profile data-pipeline exec -T kafka \
    /opt/kafka/bin/kafka-console-consumer.sh \
    --bootstrap-server localhost:9092 --topic anomalies \
    --from-beginning --timeout-ms 5000 >"$WORK_DIR/anomalies-verified.jsonl" 2>/dev/null || true
grep -qF "$anomaly_marker" "$WORK_DIR/anomalies-verified.jsonl" \
    || fail "Le marqueur du test invalide n'a pas été trouvé dans anomalies."
printf 'Topic anomalies : marqueur %s retrouvé dans le message brut.\n' "$anomaly_marker"

step "Exécution hors ligne du DAG Airflow avec son cache Open-Meteo"
run_timeout 150s docker compose --profile airflow up -d --wait --wait-timeout 90 airflow-postgres
run_timeout 240s docker compose --profile airflow run --rm -T --no-deps airflow \
    airflow dags test irrigation_daily_dataops "$AIRFLOW_ISSUE_DATE" \
    --conf "{\"issue_date\":\"$AIRFLOW_ISSUE_DATE\",\"offline\":true}"

step "Export local, API FastAPI et comparaison de l'inférence"
run_timeout 60s "$PYTHON" -m irrigation_edge_ai.edge_model \
    --training-model "$MODEL_DIR/selected_model.joblib" \
    --probes docs/edge/examples_j1.json --output "$EDGE_MODEL"
IRRIGATION_EDGE_MODEL="$EDGE_MODEL" \
    "$PYTHON" -m uvicorn irrigation_edge_ai.edge_api:create_app \
    --factory --host 127.0.0.1 --port 8000 >"$WORK_DIR/edge-api.log" 2>&1 &
API_PID=$!
for attempt in $(seq 1 30); do
    if curl --fail --silent --max-time 2 \
        http://127.0.0.1:8000/health >"$WORK_DIR/edge-health.json"; then
        break
    fi
    kill -0 "$API_PID" 2>/dev/null || {
        cat "$WORK_DIR/edge-api.log" >&2
        fail "L'API FastAPI Edge s'est arrêtée au démarrage."
    }
    sleep 1
done
[[ -s "$WORK_DIR/edge-health.json" ]] || fail "GET /health a expiré."
curl --fail --silent --max-time 2 http://127.0.0.1:8000/health
printf '\n'
"$PYTHON" - "$DATASET" "$MODEL_DIR/selected_model.joblib" <<'PY'
import json
import math
import sys
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pandas as pd

from dashboard.services.data import load_historical_data
from dashboard.services.model import (
    build_prediction_features,
    load_local_model_metadata,
    predict_observation,
)

dataset, model_path = map(Path, sys.argv[1:])
observations = load_historical_data(dataset)
parcel = "Aït Melloul · ERA5 (30.25, -9.50)"
parcel_rows = observations.loc[observations["parcel"] == parcel]
issue_date = parcel_rows["date"].max().date()
local = predict_observation(
    observations, parcel=parcel, issue_date=issue_date, model_path=model_path
)
features = build_prediction_features(
    observations, parcel=parcel, issue_date=issue_date
)
request = Request(
    "http://127.0.0.1:8000/predict",
    data=json.dumps(features).encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urlopen(request, timeout=10) as response:
    edge = json.load(response)
if not math.isclose(
    float(local["prediction_mm_day"]),
    float(edge["prediction_mm_day"]),
    rel_tol=0,
    abs_tol=1e-10,
):
    raise SystemExit("La prédiction locale diffère de la réponse FastAPI.")
metadata, error = load_local_model_metadata(model_path)
if metadata is None or error:
    raise SystemExit(f"Métadonnées locales absentes : {error}")
if edge["model_version"] != metadata["model_version"]:
    raise SystemExit("La version de l'API diffère de l'artefact local.")
if edge["unit"] != "mm/jour" or edge["horizon_days"] != 1:
    raise SystemExit("Contrat de sortie FastAPI invalide.")
print(
    f"J={issue_date}, J+1={local['date']}, modèle={edge['model_version']}, "
    f"local={local['prediction_mm_day']:.12f}, "
    f"API={edge['prediction_mm_day']:.12f} mm/jour, "
    f"écart={abs(local['prediction_mm_day'] - edge['prediction_mm_day']):.3g}"
)
invalid = dict(features)
invalid.pop(next(iter(invalid)))
try:
    urlopen(
        Request(
            "http://127.0.0.1:8000/predict",
            data=json.dumps(invalid).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        ),
        timeout=10,
    )
except HTTPError as error:
    if error.code != 422:
        raise SystemExit(f"Entrée incomplète : HTTP {error.code}, 422 attendu.")
    print(f"Entrée incomplète refusée : HTTP {error.code}.")
else:
    raise SystemExit("L'API a accepté une entrée incomplète.")
PY

step "Mesure locale du modèle Edge et taille de l'artefact"
run_timeout 120s "$PYTHON" scripts/benchmark_edge.py \
    model "$EDGE_MODEL" docs/edge/examples_j1.json
run_timeout 120s "$PYTHON" scripts/benchmark_edge.py \
    api "$EDGE_MODEL" docs/edge/examples_j1.json
"$PYTHON" - "$EDGE_MODEL" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
print(f"Artefact: {path} — {path.stat().st_size} octets")
PY

step "Démarrage et vérification HTTP du dashboard Streamlit"
MODEL_PATH="$MODEL_DIR/selected_model.joblib" \
MODEL_METADATA_PATH="$MODEL_DIR/run_metrics.json" \
HISTORICAL_DATA_PATH="$DATASET" \
EDGE_API_URL="http://127.0.0.1:8000" \
MLFLOW_TRACKING_URI="$TRACKING_URI" \
DATAOPS_REPORTS_PATH="data/airflow/output/reports/irrigation_daily_dataops" \
    "$PYTHON" -m streamlit run dashboard/app.py \
    --server.address 127.0.0.1 --server.port 8501 --server.headless true \
    >"$WORK_DIR/dashboard.log" 2>&1 &
DASHBOARD_PID=$!
for attempt in $(seq 1 30); do
    if curl --fail --silent --max-time 2 \
        http://127.0.0.1:8501/_stcore/health; then
        printf '\n'
        break
    fi
    kill -0 "$DASHBOARD_PID" 2>/dev/null || {
        cat "$WORK_DIR/dashboard.log" >&2
        fail "Le dashboard Streamlit s'est arrêté au démarrage."
    }
    sleep 1
done
curl --fail --silent --max-time 2 --output /dev/null \
    http://127.0.0.1:8501/ \
    || fail "La page Streamlit n'est pas accessible."
printf 'Dashboard HTTP disponible sur http://127.0.0.1:8501\n'

printf '\nDémonstration exécutée. Les conteneurs et volumes persistants ne sont pas supprimés.\n'
