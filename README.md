# Irrigation Edge AI

Prévision des besoins en irrigation par IA à l’edge — projet Master IA et Systèmes Embarqués.

## État du projet

Le socle Python et le simulateur CPU produisent 20 mesures synthétiques JSONL. La pipeline V0.1 ajoute Kafka, un consumer ETL et PostgreSQL; elle est opt-in via le profil `data-pipeline`. Le serveur MLflow reste isolé derrière le profil `mlops`.

- [Diagrammes et contrat de données](docs/architecture.md)
- [Baseline agronomique ETc et protocole d’évaluation](docs/irrigation-reference/05_baseline_agronomique.md)
- [Prétraitement temporel TMGROUP-17](docs/datasets/TMGROUP-17-preprocessing.md)
- [Protocole d’entraînement CPU v1](docs/irrigation-reference/06_modeling_v1.md)
- [Sélection du modèle et analyse finale TMGROUP-20](docs/irrigation-reference/07_model_selection_and_errors.md)
- [CI Jenkins : Ruff et Pytest](docs/JENKINS_CI.md)
- [Validation packaging et modèle TMGROUP-28](#tmgroup-28--packaging-modèle-et-smoke-ci)
- [Démarrage et migrations Kafka/PostgreSQL](database/migrations/README)
- [Décisions d’architecture sur Confluence](https://dataopsfsa.atlassian.net/wiki/spaces/IRRIG/pages/5570561)

## Démo locale sur un PC de 8 Go

Prérequis Docker sous Ubuntu · Git, Docker Engine démarré et Docker Compose v2. Le premier build demande Internet. La démo utilise le CPU et des données synthétiques.

```bash
git clone https://github.com/Charkifatima/irrigation-edge-ai.git
cd irrigation-edge-ai
docker compose config -q
docker compose build dev
docker compose run --rm dev python -m unittest discover -s tests -v
docker compose run --rm edge-sim
```

Les tests disponibles doivent réussir, puis le simulateur produit 20 lignes JSON et s’arrête automatiquement. Le service de développement et le simulateur sont plafonnés à 256 Mio et 1 CPU. Kafka et PostgreSQL sont optionnels et plafonnés respectivement à 1 Gio et 512 Mio; MLflow reste plafonné à 1,5 Gio. Exécuter les commandes successivement sur un PC de 8 Go. Le [guide Docker](docs/DOCKER.md) détaille la capture JSONL et la configuration pour Docker Snap.

### Exécution avec Python

Utiliser Python 3.11 ou supérieur avec `pip` et `venv`. Sous Ubuntu, installer le paquet `python3-venv` correspondant si `ensurepip` manque. Depuis la racine du dépôt cloné :

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
python -m irrigation_edge_ai.simulator --count 20 --seed 42 --interval 0
```

### Collecte météo historique Open-Meteo

Le collecteur utilise l’API historique officielle Open-Meteo et le modèle de
réanalyse ERA5. Les coordonnées par défaut (33.5731, -7.5898, Casablanca)
sont des coordonnées de démonstration configurables, pas celles d’une parcelle
validée. La parcelle, sa culture et les coordonnées réelles restent à confirmer.
Les fichiers sont enregistrés dans `data/raw/open_meteo/`, dossier ignoré par Git.
La commande ne démarre aucun service Kafka, PostgreSQL ou Airflow.

```bash
python -m irrigation_edge_ai.weather_collect \
  --latitude 33.5731 --longitude -7.5898 \
  --start-date 2024-06-01 --end-date 2024-06-07
```

Le cache est propre à chaque jeu de paramètres. Pour reconstruire le CSV à
partir du JSON déjà téléchargé, sans accès réseau :

```bash
python -m irrigation_edge_ai.weather_collect \
  --latitude 33.5731 --longitude -7.5898 \
  --start-date 2024-06-01 --end-date 2024-06-07 --offline
```

Chaque cache contient `response.json` (réponse brute), `weather.csv` (une ligne
par jour) et `metadata.json` (paramètres, coordonnées demandées et retournées,
période, fuseau, unités, téléchargement UTC et checksum SHA-256). Le CSV fournit
les températures moyenne/minimale/maximale (°C), l’humidité relative moyenne
journalière (%) calculée depuis les valeurs horaires, les heures d’humidité
manquantes, les précipitations (mm/jour), le vent maximal à 10 m (km/h), le
rayonnement solaire journalier (MJ/m²/jour), l’ET0 FAO-56 (mm/jour) et
`missing_variables`, qui liste explicitement les valeurs ou heures manquantes.
L’API agrège ses variables journalières sur 24 heures ; l’humidité journalière
est la moyenne des observations horaires disponibles. Le modèle ERA5 est
une réanalyse sur grille d’environ 0,25° (~25 km), et non une observation de la
parcelle. Ce collecteur ne demande pas d’humidité du sol.

L’accès gratuit Open-Meteo est réservé à l’usage non commercial, sans garantie
de disponibilité ; les quotas publiés sont de 600 appels/minute, 5 000/heure,
10 000/jour et 300 000/mois. Les requêtes couvrant plus de 2 semaines ou plus de
10 variables peuvent compter comme plusieurs appels. Vérifier les conditions et
quotas à jour sur [la page tarifaire Open-Meteo](https://open-meteo.com/en/pricing).
Créditer Open-Meteo et ses sources de données (licence CC BY 4.0), et signaler
toute modification. Les données synthétiques du simulateur restent distinctes
des données réelles de réanalyse.

## TMGROUP-40 · DAG quotidien Airflow

Le profil Airflow est sélectif et utilise une base PostgreSQL isolée pour ses
métadonnées. Il collecte et valide la météo, construit les features causales
J+1 et écrit un CSV idempotent avec bilan par run. Les services Kafka, MLflow
et PostgreSQL métier ne sont pas démarrés par ce profil. Les étapes de
configuration des secrets locaux, du démarrage sélectif, des tests et des
reprises sont décrites dans le [guide TMGROUP-40 Airflow](docs/dataops/TMGROUP-40-airflow-dag.md).

## TMGROUP-43 · entraînement ML orchestré

Le DAG `irrigation_ml_training` valide le dataset historique, lance
`modeling.train` avec une seed explicite, enregistre les paramètres/métriques
et les artefacts dans MLflow, puis applique des seuils MAE/RMSE configurables.
Une version Registry/candidate n'est créée que si le gate passe; les seuils
non atteints bloquent toute tentative de candidat et toute promotion reste
toujours explicite. La procédure, les variables sans secret et la preuve
attendue sont documentées dans [TMGROUP-43](docs/dataops/TMGROUP-43-airflow-ml-training.md).

## TMGROUP-21 · MLflow Tracking local

Docker Compose v2 et Python 3.11 ou supérieur sont requis. Le serveur MLflow 3.18.0 est isolé du simulateur, limité à 1,5 Gio, 1 CPU et un worker. Il utilise son exécuteur local pour une instance unique, et ne démarre qu’avec le profil `mlops`. Son interface est publiée uniquement sur `127.0.0.1:5001` par défaut. L’URI depuis Ubuntu est `http://127.0.0.1:5001`; depuis un autre conteneur du projet, utilisez `http://mlflow:5000`.

```bash
docker compose --profile mlops config -q
docker compose --profile mlops build mlflow
docker compose --profile mlops up -d --wait mlflow

python3 -m venv .venv
.venv/bin/python -m pip install -e ".[mlflow]"
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m irrigation_edge_ai.mlflow_smoke
```

Le client crée ou retrouve l’expérience `Irrigation-Edge-AI`, puis enregistre des paramètres, la métrique `demo_score` et `smoke-test.json`. Ces valeurs sont des données de démonstration uniquement. Le serveur utilise `mlflow==3.18.0`; l’extra client installe la version correspondante `mlflow-skinny==3.18.0`, suffisante pour accéder au serveur HTTP sans installer les dépendances des fonctions ML. Ouvrir l’interface sur <http://127.0.0.1:5001>.

Le suivi d'expériences n'est pas le Model Registry. Pour enregistrer des
versions MLflow chargeables, gérer les alias et effectuer un rollback
contrôlé, consulter le [guide TMGROUP-42](docs/mlops/TMGROUP-42-model-registry.md).

Pour vérifier l’intégration HTTP de façon explicite :

```bash
RUN_MLFLOW_INTEGRATION=1 \
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m pytest -q tests/test_mlflow_integration.py
```

Pour prouver la persistance, conserver le `run_id` affiché par le smoke test, recréer le conteneur, puis demander au même client de relire ce run et son artefact :

```bash
docker compose --profile mlops up -d --force-recreate --wait mlflow
MLFLOW_SMOKE_RUN_ID="remplacer-par-le-run_id-affiché" \
RUN_MLFLOW_INTEGRATION=1 \
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m pytest -q tests/test_mlflow_integration.py
```

Pour utiliser un autre port hôte, définir `MLFLOW_PORT` (par exemple `MLFLOW_PORT=5002 docker compose --profile mlops up -d --wait mlflow`), puis adapter `MLFLOW_TRACKING_URI`. Arrêter sans supprimer les données persistées avec `docker compose --profile mlops down` (ne pas ajouter `-v`). Les dépendances MLflow sont optionnelles et installées explicitement pour le client; les tests habituels n’ont pas besoin d’un serveur actif.

## Dashboard de démonstration TMGROUP-44

Le dashboard Streamlit visualise le CSV météo historique TMGROUP-14 ou les
observations PostgreSQL si la base est configurée et accessible. Il peut lancer
le modèle entraîné local existant pour prédire son proxy J+1 ; il ne remplace
pas le modèle par une formule. Voir le [guide du dashboard](docs/dashboard.md)
pour l'installation, Docker, les sources et les limites.

Lancement local depuis la racine après installation de l'extra :

```bash
python -m pip install -e ".[dashboard]"
PYTHONPATH=. streamlit run dashboard/app.py
```

Le modèle local `models/irrigation_proxy/selected_model.joblib` et ses métriques
ne sont pas versionnés. En leur absence, l'interface démarre, mais désactive
explicitement la prédiction jusqu'à l'entraînement du modèle.

## TMGROUP-51 · Monitoring de la dérive météo

La section Model Monitoring compare les features météo du jeu d'entraînement
enregistré à une fenêtre configurable d'observations PostgreSQL ou d'historique
rejoué. Le calcul PSI fonctionne également hors ligne et peut être exporté en
JSON. Voir le [guide TMGROUP-51](docs/dataops/TMGROUP-51-data-drift.md) pour les
commandes, la provenance de la référence et l'interprétation des alertes.

## Organisation

| Chemin | Rôle |
|---|---|
| `src/irrigation_edge_ai/` | Package Python du projet |
| `dashboard/` | Interface Streamlit et adaptateurs de données / monitoring |
| `tests/` | Tests automatisés |
| `data/` | Règles de gestion et dossiers de données locales |
| `docs/CONTRIBUTING.md` | Conventions de branches, commits et revues |
| `docs/JENKINS_CI.md` | Configuration de la CI Jenkins et intégration GitHub |
| `.github/pull_request_template.md` | Modèle commun de Pull Request |
| `pyproject.toml` | Métadonnées et installation du package |
| `.gitignore` | Exclusion des environnements, secrets et données générées |

## TMGROUP-28 · Packaging, modèle et smoke CI

La CI Jenkins sépare les tests unitaires du smoke test réel du pipeline. Les tests
sur fixtures ou cache figé couvrent le packaging, le chargement de l’artefact,
le contrat d’entrée et la reproductibilité des prédictions. Le stage Jenkins
« Model pipeline smoke » exécute ensuite l’entraînement réel sur le jeu météo
TMGROUP-14, puis une prédiction sur une date fixe.

Exécuter les validations locales :

```bash
.venv/bin/python -m pip install "build==1.3.0"
.venv/bin/python -m pip install --no-build-isolation -e ".[registry,edge,dashboard]"
.venv/bin/python -m pytest -q tests/test_packaging.py tests/test_modeling.py tests/test_temporal_preprocessing.py
python -m irrigation_edge_ai.modeling train \
  --input datasets/tmg14/weather_2021_2025.csv \
  --output-dir models/tmg28-smoke \
  --preprocessing-dir data/processed/tmg28-smoke \
  --seed 42
python -m irrigation_edge_ai.modeling predict \
  --input datasets/tmg14/weather_2021_2025.csv \
  --model models/tmg28-smoke/selected_model.joblib \
  --date 2025-06-05 --area-m2 10000
```

La recette Jenkins conserve `reports/pytest.xml`,
`reports/tmg28-prediction.json` et `reports/tmg28-smoke-proof.json` comme
artefacts fingerprintés. Le fichier de preuve contient l’horodatage UTC,
le commit Git, le SHA-256 du dataset utilisé et la prédiction produite. Une
preuve locale datée doit être conservée avec la revue de PR ; Jenkins doit
exécuter la recette séparément des tests figés. Les JSON historiques inclus dans
cette contribution proviennent d'un checkout signalé comme modifié (`git_dirty`)
et d'une empreinte de dataset différente du snapshot Linux validé ; ils ne
remplacent pas une preuve générée sur le commit final de `main`.

## Contribution

Lire [les conventions de l’équipe](docs/CONTRIBUTING.md). Chaque changement passe par une branche liée à un ticket Jira puis une Pull Request vers `main`, relue par un autre équipier.

Ne jamais commiter les fichiers `.env`, mots de passe, clés privées ou données locales. Les dossiers `data/raw/` et `data/processed/` sont ignorés, sauf leurs fichiers `.gitkeep`.

### TMGROUP-24 et TMGROUP-25 — Export et prédiction locale

Le pipeline entraîné peut être exporté en Joblib et servi localement avec
FastAPI. Le [guide d’export et de test de l’API](docs/edge/TMGROUP-24-25.md)
décrit le chemin MLflow Registry, la démonstration CPU et les mesures.

La [recette TMGROUP-26 de démonstration de bout en bout](docs/demo/TMGROUP-26.md)
rassemble les preuves de validation, les limites observées et le script
reproductible. La chaîne Kafka/PostgreSQL reste conditionnée à la configuration
locale du secret PostgreSQL existant.

### TMGROUP-23 — Versionner et réentraîner le modèle

Le [guide de réentraînement et de retour arrière](docs/mlops/TMGROUP-23-reentrainement.md)
décrit la traçabilité du jeu de données, la validation d’une version et la
vérification de la version réellement chargée par l’API Edge.
