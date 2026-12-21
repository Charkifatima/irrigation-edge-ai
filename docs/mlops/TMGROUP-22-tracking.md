# TMGROUP-22 — suivi des expériences de modélisation

## Architecture

`modeling train` exécute une seule fois le preprocessing TMGROUP-17 et les
trois modèles réels (`linear_regression`, `random_forest`,
`gradient_boosting`). Il sélectionne le modèle uniquement par MAE sur la
validation 2024. La persistance reste une baseline, pas un run MLflow; le test
2025 demeure réservé et n'est jamais utilisé pour entraîner ou sélectionner.

Après l'entraînement, `experiment_tracking.log_training_runs` crée un run dans
`Irrigation-Proxy-Forecasting` pour chaque candidat entraîné. Il journalise
algorithme, hyperparamètres, seed, métriques/durées de validation, versions,
commit Git, origine et SHA-256 du dataset, périodes/effectifs des trois splits,
version du proxy, schéma et artefacts. Les tags `jira_issue=TMGROUP-22` et
`run_type=real-model-training` distinguent ces expériences réelles des runs
de démonstration `Irrigation-Edge-AI` de TMGROUP-21.

Le tracking utilise `MLFLOW_TRACKING_URI`, ou par défaut
`http://127.0.0.1:5001`. Si le client ou le serveur est indisponible,
l'entraînement et les prédictions déjà calculées restent valides. Un fichier
JSON par candidat est écrit dans `models/irrigation_proxy/mlflow_fallback/`
(ou dans le `--output-dir` choisi); les fichiers référencés y restent
disponibles localement. Un avertissement décrit explicitement l'indisponibilité.

## Installation

Python 3.11+ est requis. Depuis la racine du dépôt :

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[ml,mlflow]"
```

`mlflow-skinny==3.18.0` est le client facultatif. Le serveur fourni par le
profil Compose `mlops` reste un service distinct et n'est ni créé ni démarré
par le code d'entraînement.

## Entraîner et journaliser

Démarrer au préalable le serveur TMGROUP-21 si une journalisation distante est
souhaitée, puis exécuter depuis la racine :

```bash
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m irrigation_edge_ai.modeling train \
  --input datasets/tmg14/weather_2021_2025.csv \
  --output-dir models/irrigation_proxy \
  --preprocessing-dir data/processed/tmg17 \
  --seed 42
```

Chaque run inclut uniquement les métriques calculées sur la validation. Le
rapport identifie explicitement les scores comme des erreurs face au proxy
agronomique TMGROUP-18, et non comme des mesures de performance d'irrigation
terrain.

## Consulter les expériences

Ouvrir <http://127.0.0.1:5001>, sélectionner `Irrigation-Proxy-Forecasting`,
puis filtrer avec `tags.jira_issue = TMGROUP-22` et
`tags.run_type = real-model-training`. Trois runs sont créés par entraînement
réussi, un par algorithme; leurs `run_id` sont inclus dans le JSON final
`run_metrics.json`.

Les valeurs hors ligne se consultent dans les fichiers
`mlflow_fallback/<algorithme>_run.json`. Elles sont des enregistrements locaux,
pas des runs présents dans l'interface MLflow.

## Artefacts et réutilisation du modèle

Les runs comprennent les rapports, prédictions de validation, métadonnées,
schéma et pipeline de preprocessing. Seul le run du modèle retenu contient
l'artefact `model/selected_model.joblib`; le même fichier reste dans le
`--output-dir` local.

Pour télécharger cet artefact depuis un run :

```python
from mlflow.tracking import MlflowClient

client = MlflowClient(tracking_uri="http://127.0.0.1:5001")
model_path = client.download_artifacts(
    "RUN_ID",
    "model/selected_model.joblib",
    dst_path="models/downloaded",
)
```

Le fichier conserve le contrat `joblib` existant, avec le pipeline complet,
le modèle sélectionné, le nom ordonné des features et la version du schéma.
Il peut être utilisé sans conversion par la commande existante :

```bash
.venv/bin/python -m irrigation_edge_ai.modeling predict \
  --input datasets/tmg14/weather_2021_2025.csv \
  --model models/downloaded/selected_model.joblib \
  --date 2025-06-05
```

## Reproduire un entraînement

Repartir du même commit indiqué par `git_commit`, du même fichier source
identifié par `dataset_origin` et `dataset_sha256`, de la même seed et des
mêmes versions de Python et scikit-learn. Les hyperparamètres effectifs sont
journalisés sous `model.*`; les features sont aussi ordonnées sous
`feature_order_0`, `feature_order_1`, etc., et le schéma versionné est joint
au run. Le commit Git et l'indicateur d'arbre modifié sont enregistrés pour
signaler les entraînements non reproductibles depuis le seul commit. Les
périodes et effectifs train/validation/test sont ceux de
`dataset_metadata.json`. Le test 2025 reste exclu de la sélection.

Un run avec `run_type=real-model-training` ne doit pas être confondu avec le
smoke test synthétique TMGROUP-21. Aucun Model Registry n'est utilisé par ce
flux.
