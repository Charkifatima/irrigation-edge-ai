# TMGROUP-43 - DAG Airflow d'entraînement ML

Le DAG `irrigation_ml_training` exécute une chaîne reproductible après
validation du dataset historique:

1. validation du chemin, des colonnes, du nombre de lignes et des valeurs;
2. calcul du SHA-256 du dataset;
3. entraînement avec `seed=42` par défaut;
4. tracking MLflow des paramètres, métriques et artefacts;
5. gate MAE/RMSE du modèle sélectionné;
6. création d'une version Registry et alias `candidate` uniquement si le gate
   passe.

La promotion champion reste une opération gouvernée et explicite; ce DAG ne
promouvoit jamais automatiquement.

## Configuration locale

Ne pas versionner de mot de passe, token ou clé privée. Exposer uniquement:

```text
MLFLOW_TRACKING_URI=http://mlflow:5000
TMGROUP43_MAX_MAE_MM_DAY=5.0
TMGROUP43_MAX_RMSE_MM_DAY=6.0
TMGROUP43_REGISTRY_ACTOR=airflow-tmg43
```

Avec le profil Airflow et MLflow actifs, déclencher le DAG depuis l'UI ou l'CLI
avec une configuration optionnelle:

```json
{
  "dataset": "/opt/airflow/datasets/tmg14/weather_2021_2025.csv",
  "seed": 42,
  "output_dir": "/opt/airflow/models/tmg43",
  "preprocessing_dir": "/opt/airflow/data/tmg43/preprocessing"
}
```

Les chemins datasets sont montés en lecture seule et les sorties modèles sont
dans le volume projet.

## Validation

```bash
.venv/bin/python -m pytest -q tests/test_tmg43_orchestration.py
.venv/bin/python -m compileall -q dags src
```

Une démonstration vérifiable doit conserver:

- l'URL/identifiant du run MLflow consultable;
- les paramètres `dataset_sha256`, `seed` et `algorithm`;
- les métriques et les artefacts du modèle sélectionné;
- le rapport JSON du gate;
- la version/candidate Registry si les seuils passent;
- la preuve qu'un run sous seuil reste bloqué et ne crée pas de promotion.
