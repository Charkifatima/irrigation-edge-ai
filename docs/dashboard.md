# TMGROUP-44 — Dashboard Irrigation Edge AI

## Objectif et état des intégrations

Le dashboard Streamlit présente séparément les observations météo quotidiennes,
les mesures capteurs, les rapports d'exécution Airflow, les informations MLflow
et les prédictions du modèle. L'historique TMGROUP-14 provient de l'API
Open-Meteo (réanalyse ERA5, point de grille d'Aït Melloul), et non d'une station
ou d'une parcelle suivie en temps réel.

Le dashboard vérifie `GET /health` sur l'API Edge TMGROUP-25. Si elle annonce un
modèle prêt, les prédictions passent par `POST /predict`; sa réponse fournit la
version, la provenance, l'unité et l'horizon réellement utilisés. Si l'API est
indisponible, le dashboard signale explicitement et utilise l'artefact local
compatible lorsqu'il existe. Une erreur de `/predict` ne déclenche pas de
bascule silencieuse. Les rapports du DAG `irrigation_daily_dataops` alimentent
le statut et l'historique DataOps.

## Architecture

- `dashboard/app.py` : navigation, indicateurs, graphiques Plotly et vues de
  monitoring.
- `dashboard/services/data.py` : chargement CSV/PostgreSQL, normalisation et
  contrôles de qualité.
- `dashboard/services/model.py` : adaptation des observations à l'inférence
  locale et construction/validation des 24 features météo Edge.
- `dashboard/services/monitoring.py` : contrôles HTTP de l'API Edge, santé
  MLflow, lecture du run MLflow et de sa provenance.
- `dashboard/services/dataops.py` : lecture des rapports JSON du DAG et
  rattachement des diagnostics d'échec.
- `src/irrigation_edge_ai/modeling.py` : prédiction J+1 avec l'artefact entraîné
  et génération de features existante.

PostgreSQL, s'il est configuré et joignable, est prioritaire. Les lignes
`weather_measurements` et les mesures de `parcels`/`sensors`/`measurements`
sont chargées dans deux tables distinctes : seules les premières alimentent
les prédictions, les secondes sont réservées aux graphiques capteurs. Le
dashboard rejette les dates météo quotidiennes dupliquées. Si aucune météo
PostgreSQL n'est disponible, le CSV versionné
`datasets/tmg14/weather_2021_2025.csv` est utilisé. Les erreurs de source sont
affichées; aucune observation de remplacement n'est fabriquée.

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
Airflow, MLflow ou l'API Edge automatiquement. Les rapports Airflow sont montés
en lecture seule sous `/app/data/airflow/output`. Définir `EDGE_API_URL` dans
`.env` vers une API joignable depuis le réseau du conteneur (par exemple le nom
d'un service Edge sur le même réseau Compose); en son absence, le dashboard
signale l'API indisponible et utilise le modèle local compatible.

```bash
docker compose --profile dashboard config -q
docker compose --profile dashboard up --build dashboard
```

Le service Dashboard conserve sa limite Compose de 256 Mio et 1 CPU. Mesure
de validation du 20 décembre 2026 : le conteneur préconstruit a consommé
188,6 Mio après ouverture de la vue DataOps; le lancement local Streamlit a
atteint 262,6 Mio RSS après chargement de la vue générale. Le test Compose
utilisait l'image déjà disponible, sans rebuild, et son artefact local n'a pas
pu être chargé par l'environnement de cette image : aucune prédiction locale
n'a été affichée. Les limites de version du modèle sont détaillées ci-dessous.

Configurer `STREAMLIT_PORT` dans l'environnement (8501 par défaut). Pour
connecter le dashboard au PostgreSQL Compose déjà démarré, utiliser le même
projet Compose et ses variables `POSTGRES_USER`, `POSTGRES_PASSWORD` et
`POSTGRES_DB` :

```bash
docker compose --profile data-pipeline --profile dashboard \
  up --build -d postgres dashboard
```

Les montages des modèles et rapports sont en lecture seule. La base et le
tracking restent des services opt-in distincts ; MLflow doit être démarré avec
le profil `mlops` si sa santé et le run réel doivent être consultables. Depuis
le conteneur dashboard, son URI est `http://mlflow:5000`.

## Configuration

| Variable | Défaut | Usage |
|---|---|---|
| `HISTORICAL_DATA_PATH` | `datasets/tmg14/weather_2021_2025.csv` | CSV météo versionné |
| `MODEL_PATH` | `models/irrigation_proxy/selected_model.joblib` | Artefact d'inférence local |
| `MODEL_METADATA_PATH` | `models/irrigation_proxy/run_metrics.json` | Métriques et provenance enregistrées |
| `EDGE_API_URL` | `http://127.0.0.1:8000` | Base URL de l'API Edge (`/health` et `/predict`); vide pour désactiver |
| `DATAOPS_REPORTS_PATH` | `data/airflow/output/reports/irrigation_daily_dataops` | Rapports JSON du DAG |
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
météo et capteurs sont séparés, avec des axes temporels et des unités adaptés à
chaque source. Le filtre de période se calcule par rapport à la date la plus
récente de la série consultée.

Les données CSV sont une réanalyse quotidienne ERA5 2021–2025. PostgreSQL peut
contenir des historiques rejoués depuis le cache Open-Meteo et des mesures du
schéma capteur ; le champ `simulated` est présenté sans assimiler `false` à une
preuve de capteur physique opérationnel. L'âge des données est calculé par
rapport à l'heure actuelle : une source ancienne n'est donc pas présentée comme
fraîche ou temps réel.

## Fonctionnement et limites de la prédiction

L'onglet « Prédiction IA » sélectionne une date J existante et utilise les huit
observations météo quotidiennes uniques de J−7 à J. Une fenêtre incomplète,
dupliquée, future, capteur ou contenant une variable météo manquante est refusée
avant l'inférence. Les 24 variables sont construites avec le générateur météo
du dépôt. Si `/health` est prêt, l'API reçoit ces features via `/predict`;
sinon, le modèle local compatible et son prétraitement entraîné sont utilisés.
Le résultat réel affiche le mode, le nom, la version, la provenance, l'unité et
l'horizon retournés par le modèle utilisé. Une erreur `/predict` est affichée,
sans exécuter un autre modèle à sa place.

Pour générer les artefacts absents après un clone :

```bash
python -m irrigation_edge_ai.modeling train
```

Le script entraîne les modèles existants, écrit `models/irrigation_proxy/` et
le prétraitement sous `data/processed/tmg17/`. Ces artefacts restent locaux et
ignorés par Git. Tant qu'ils ne sont pas présents, l'interface indique que la
prédiction est indisponible. Joblib exige aussi un environnement compatible
avec les versions Python/scikit-learn inscrites dans les métadonnées; un artefact
illisible est refusé. Dans ce cas, réentraîner dans l'environnement utilisé par
le dashboard ou configurer une API Edge compatible.

La cible `net_irrigation_proxy_mm_day` est un proxy agronomique TMGROUP-18, pas
un besoin mesuré sur le terrain ni une prescription. Quand MLflow est joignable,
le dashboard lit le vrai run référencé par `run_id`, son statut, son expérience,
sa date et ses métriques. Hors ligne, il affiche les métriques de validation
enregistrées dans `run_metrics.json` comme telles, sans les attribuer à une
lecture live de MLflow. Une version locale est dérivée des métadonnées de
l'artefact effectivement chargé; une version Edge vient de l'API.
Le monitoring TMGROUP-51 reconstruit les distributions des features météo
à partir du split d'entraînement enregistré et calcule le PSI sur une fenêtre
de comparaison configurable. La source, les dates, les effectifs et les scores
figurent dans Model Monitoring. Voir le [guide TMGROUP-51](dataops/TMGROUP-51-data-drift.md)
pour les critères de compatibilité, les commandes et les limites statistiques.

## DataOps et qualité

Le nombre d'observations, les dates, la complétude, la fraîcheur, les sources,
la disponibilité DB/MLflow, les états simulés et les bilans du dernier pipeline
proviennent des données ou rapports existants. Le panneau DataOps montre le
statut, l'horodatage, la durée, le nombre traité, les erreurs et l'historique
JSON; les champs absents d'un rapport restent « Non disponible ». La qualité
compte les cellules manquantes des variables attendues par type de source. Les seuils de plausibilité sont :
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
dans les tests. Le test de contrat API utilise une réponse HTTP simulée; les
vérifications MLflow et Airflow réelles restent conditionnelles à leurs services
ou images correspondants.
