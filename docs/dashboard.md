# TMGROUP-44 — Dashboard Irrigation Edge AI

## Objectif et état des intégrations

Le dashboard Streamlit présente les observations météo, la qualité des données,
les informations d'entraînement et une prédiction du modèle local existant.
C'est un prototype de démonstration : l'historique TMGROUP-14 provient de
l'API Open-Meteo (réanalyse ERA5, point de grille d'Aït Melloul), et non d'une
station ou d'une parcelle suivie en temps réel.

Le dépôt ne versionne actuellement ni serveur FastAPI/endpoint `/predict`, ni
DAG Airflow. Ces états apparaissent comme « Non disponible » ; aucun succès de
pipeline ni disponibilité d'API n'est supposé. Le dashboard appelle directement
le modèle local via `irrigation_edge_ai.modeling`, en réutilisant ses variables,
son prétraitement et son horizon J+1.

## Architecture

- `dashboard/app.py` : navigation, indicateurs, graphiques Plotly et vues de
  monitoring.
- `dashboard/services/data.py` : chargement CSV/PostgreSQL, normalisation et
  contrôles de qualité.
- `dashboard/services/model.py` : adaptation des observations à l'inférence
  existante.
- `dashboard/services/monitoring.py` : lecture du rapport d'entraînement et
  vérification de santé MLflow.
- `src/irrigation_edge_ai/modeling.py` : prédiction J+1 avec l'artefact entraîné
  et génération de features existante.

PostgreSQL, s'il est configuré et joignable, est prioritaire. Les lignes
`weather_measurements` alimentent les variables météo ; les mesures des tables
`parcels`/`sensors`/`measurements` sont ajoutées quand ces tables existent.
Sinon, le CSV versionné `datasets/tmg14/weather_2021_2025.csv` est utilisé et
la source/failure PostgreSQL est affichée. Les variables absentes restent
manquantes ; aucun jeu de données de démonstration n'est fabriqué.

## Installation locale

Python 3.11+ est requis. Depuis la racine :

```bash
python -m pip install -e ".[dashboard]"
PYTHONPATH=. streamlit run dashboard/app.py
```

L'interface écoute par défaut sur `http://localhost:8501`. Pour changer le port :

```bash
streamlit run dashboard/app.py --server.port 8502
```

## Docker Compose

Le service `dashboard` est optionnel, sous le profil `dashboard`, et publié
uniquement sur la boucle locale. Il n'entraîne ni ne démarre PostgreSQL, Kafka,
Airflow ou MLflow automatiquement.

```bash
docker compose --profile dashboard config -q
docker compose --profile dashboard up --build dashboard
```

Configurer `STREAMLIT_PORT` dans l'environnement (8501 par défaut). Pour
connecter le dashboard au PostgreSQL Compose déjà démarré, utiliser le même
projet Compose et ses variables `POSTGRES_USER`, `POSTGRES_PASSWORD` et
`POSTGRES_DB` :

```bash
docker compose --profile data-pipeline --profile dashboard \
  up --build -d postgres dashboard
```

Le montage des modèles est en lecture seule. La base et le tracking restent des
services opt-in distincts ; MLflow doit être démarré avec le profil `mlops` si
son interface de santé est souhaitée. Depuis le conteneur dashboard, son URI est
`http://mlflow:5000`.

## Configuration

| Variable | Défaut | Usage |
|---|---|---|
| `HISTORICAL_DATA_PATH` | `datasets/tmg14/weather_2021_2025.csv` | CSV météo versionné |
| `MODEL_PATH` | `models/irrigation_proxy/selected_model.joblib` | Artefact d'inférence local |
| `MODEL_METADATA_PATH` | `models/irrigation_proxy/run_metrics.json` | Métriques et provenance enregistrées |
| `POSTGRES_USER` | non défini | Utilisateur DB |
| `POSTGRES_PASSWORD` | non défini | Mot de passe DB (ne pas commiter) |
| `POSTGRES_DB` | non défini | Base DB |
| `POSTGRES_HOST` | `postgres` | Hôte PostgreSQL |
| `POSTGRES_PORT` | `5432` | Port PostgreSQL |
| `MLFLOW_TRACKING_URI` | `http://127.0.0.1:5001` | Santé du tracking MLflow |
| `STREAMLIT_PORT` | `8501` | Port publié par Compose |

En local, définir `POSTGRES_HOST=127.0.0.1` si PostgreSQL est publié sur l'hôte.
Les variables de connexion réutilisent celles du projet ; aucun mot de passe
n'est inclus dans le code.

## Utilisation et données

La navigation offre une vue générale, la visualisation météo, « Prédiction IA »,
DataOps Monitoring, Model Monitoring et la qualité/capteurs. Les graphiques
Plotly affichent température, humidité relative et précipitations ; l'humidité
du sol n'apparaît que si la table des mesures de capteurs la fournit. Le filtre
de période se calcule relativement à la date la plus récente de la source
sélectionnée.

Les données CSV sont une réanalyse quotidienne ERA5 2021–2025. PostgreSQL peut
contenir des historiques rejoués depuis le cache Open-Meteo et/ou des mesures
du schéma capteur ; le champ `simulated` est présenté sans assimiler `false` à
une preuve de capteur physique opérationnel. L'âge des données est calculé par
rapport à l'heure actuelle : une source ancienne n'est donc pas présentée comme
fraîche ou temps réel.

## Fonctionnement et limites de la prédiction

L'onglet « Prédiction IA » sélectionne une observation J existante, construit les
features avec le générateur du dépôt et utilise le prétraitement contenu dans
`selected_model.joblib`. Le résultat affiché est celui du modèle chargé, pour
la cible déclarée et l'horizon J+1. Une erreur de chargement ou de schéma
incompatible est affichée ; aucun résultat de substitution n'est calculé.

Pour générer les artefacts absents après un clone :

```bash
python -m irrigation_edge_ai.modeling train
```

Le script entraîne les modèles existants, écrit `models/irrigation_proxy/` et
le prétraitement sous `data/processed/tmg17/`. Ces artefacts restent locaux et
ignorés par Git. Tant qu'ils ne sont pas présents, l'interface indique que la
prédiction est indisponible.

La cible `net_irrigation_proxy_mm_day` est un proxy agronomique TMGROUP-18, pas
un besoin mesuré sur le terrain ni une prescription. Les scores MAE/RMSE affichés
sont uniquement ceux réellement enregistrés pour la validation temporelle
2024 contre ce proxy. La version Registry et la date d'entraînement ne figurent
pas dans les métadonnées locales actuelles et sont indiquées comme indisponibles.
Les distributions de référence nécessaires à une dérive statistique ne sont
pas présentes : le dashboard ne calcule aucun score ni seuil de dérive.

## DataOps et qualité

Le nombre d'observations, les dates, la complétude, la fraîcheur, les sources,
la disponibilité DB/MLflow et les états simulés proviennent des données ou
rapports existants. En l'absence de DAG Airflow versionné, état et durée de
pipeline restent « Non disponible ». La qualité compte les cellules manquantes
des variables attendues par type de source. Les seuils de plausibilité sont :
température moyenne [-80, 60] °C, humidités [0, 100] %, précipitations et ET0
supérieures ou égales à zéro. Ce sont des contrôles génériques de valeurs
manifestement hors plage, pas des critères agronomiques.
Une observation est comptée valide si elle a au moins une mesure et aucune
valeur détectée hors de ces plages ; les cellules manquantes sont suivies
séparément.

## Tests

Le projet utilise `unittest` :

```bash
python -m unittest discover -s tests -p test_dashboard.py -v
python -m unittest discover -s tests -v
```

Les tests n'exigent pas de services externes ; les erreurs DB sont simulées
uniquement dans les tests. Aucun appel de prédiction API n'est testé car ce
dépôt ne fournit pas d'API FastAPI.
