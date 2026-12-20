# TMGROUP-26 — Recette de démonstration de bout en bout

## Objectif et architecture

Cette recette réutilise les composants livrés pour les tickets précédents. Elle
ne transforme pas le prototype en service temps réel et ne présente pas la
cible agronomique comme une mesure de terrain.

```text
CSV historique Open-Meteo / ERA5 en cache
  → producteur Kafka → raw_data → validation/ETL Python
  → processed_data / anomalies → PostgreSQL métier
  → Airflow (préparation des features J+1)
  → entraînement et suivi MLflow → export Joblib local
  → FastAPI (inférence locale, hors ligne) → Streamlit
```

Le dataset TMGROUP-14 couvre 2021-01-01 à 2025-12-31. Il représente la
réanalyse ERA5 sur la grille retournée (latitude 30.25, longitude -9.50) pour
la requête du point de démonstration d'Aït Melloul (30.3342, -9.4972). Ce
point régional n'est pas une parcelle instrumentée. Les 20 événements proposés
par le script sont recopiés sans modification depuis ce CSV historique et
étiquetés comme rejoués depuis le cache. Ils ne sont ni synthétiques, ni des
mesures collectées en direct. Le simulateur de capteurs synthétiques reste une
source distincte.

## État de validation

La recette locale a validé le dataset, les runs et artefacts MLflow, le modèle
exporté et l'inférence FastAPI, ainsi que le démarrage HTTP de Streamlit. Le
parcours Kafka → PostgreSQL est bloqué avant la migration : le secret
`POSTGRES_PASSWORD` attendu pour le volume PostgreSQL existant n'est pas
configuré dans l'environnement Compose. Aucune valeur secrète n'a été lue,
remplacée ou demandée dans cette documentation. Les messages déjà présents
dans Kafka ne sont pas attribués à cette démonstration.

| Composant | Test effectué | Résultat observé | Preuve | Limite |
|---|---|---|---|---|
| Données météo | `python scripts/validate_tmg14.py` | **VALIDÉ** — 1 826 jours, du 2021-01-01 au 2025-12-31, aucun trou de date, doublon ou champ météo manquant | SHA-256 `5d659f935a76dd03627d75345395aa0408e4a1a4c90a60e10241a67ddb3bf7d1` | ERA5 est une réanalyse sur grille, pas une mesure de parcelle |
| Kafka | État des conteneurs et topics `raw_data`, `processed_data`, `anomalies` | **PARTIEL** — Kafka healthy et topics présents | `docker compose ps`; inventaire des topics | 20 messages préexistants dans `raw_data` et `processed_data`; aucun lot TMGROUP-26 ne leur est attribué |
| Consumer / PostgreSQL | Préflight du rejeu et migration | **NON VALIDÉ** — le script s'arrête explicitement avant migration/rejeu | `bash scripts/demo_end_to_end.sh` renvoie `POSTGRES_PASSWORD absent de la configuration Compose` | Aucun comptage SQL du lot de démonstration; le second rejeu et l'anomalie n'ont pas été exécutés |
| Airflow | Chargement du DAG et exécution CLI hors ligne pour J=2025-11-12 | **PARTIEL** — statut réel `SUCCESS`, 8 observations traitées/nettoyées, 0 rejetée, 1 ligne de features, 0,61 s | Rapport JSON `data/airflow/output/reports/irrigation_daily_dataops/2025-11-12__manual__2025-11-12T00_00_00_00_00.json` | Interface/service Airflow unhealthy; le run J=2025-11-11 a échoué car le cache exact n'existait pas; pas de backfill ni d'alertes avancées validés |
| Modèles | Évaluation temporelle, seed et provenance | **VALIDÉ** — splits train 2021–2023 (1 094), validation 2024 (365), test réservé 2025 (364); seed 42 | `models/irrigation_proxy/run_metrics.json` | Scores contre un proxy agronomique généré, pas contre une irrigation terrain observée |
| MLflow | Runs Tracking, métriques, paramètres et artefact du modèle retenu | **VALIDÉ** — trois runs `FINISHED`; dataset et Random Forest cohérents avec l'artefact local | Runs de l'expérience `Irrigation-Proxy-Forecasting`; vérifiés par le client MLflow | Le registre observé contient des versions expérimentales `READY`; aucun alias de production n'a été observé pour les modèles interrogés |
| FastAPI / Edge | HTTP `/health`, `/predict`, schéma incomplet, et test d'inférence hors réseau | **VALIDÉ** — HTTP 200, HTTP 422 pour entrée incomplète; modèle local version `local-5d659f935a76-42` | `GET /health`; exemple `docs/edge/examples_j1.json`; test local avec accès réseau bloqué | Mesures sur hôte Linux x86-64, non sur une carte Edge dédiée |
| Streamlit | Six vues via `AppTest`, puis healthcheck et page HTTP | **VALIDÉ** — healthcheck HTTP 200 (`ok`), page HTTP 200; comparaison locale/API identique déjà vérifiée | `dashboard/app.py`; comparaison J=2025-06-05 : 5,660269845673837 mm/jour par les deux chemins, écart nul | L'interface présente les données disponibles localement; elle ne rend pas le flux temps réel |
| Jenkins | Inspection du pipeline et de ses étapes | **NON VALIDÉ** — aucun build TMGROUP-26 lancé | `Jenkinsfile` définit checkout, setup, Ruff, Pytest et JUnit | Contrôleur Jenkins non disponible dans cette session; ne pas confondre les tests locaux avec un build Jenkins |

## Prérequis et démarrage

Prérequis de la recette : Linux, Bash, Python 3.11+ avec les extras
`registry`, `edge` et `dashboard`, Docker Engine/Compose v2, les images de
développement et Airflow déjà construites, au moins 1 400 MiB de mémoire
disponible et le serveur MLflow joignable sur `127.0.0.1:5001`. Le script
vérifie ces prérequis, valide le dataset et ne supprime aucun conteneur, volume
ou donnée persistante.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[registry,edge,dashboard]"
docker compose config --quiet
docker compose --profile mlops up -d --wait mlflow
```

Le volume PostgreSQL métier utilisé par Compose est déjà initialisé avec une
authentification SCRAM. Avant le rejeu, définir dans `.env` local, ignoré par
Git, **la valeur existante** de `POSTGRES_PASSWORD` correspondant à ce volume.
Ne pas en générer une nouvelle pour remplacer le mot de passe de la base et ne
pas transmettre la valeur dans une PR, un journal ou le chat. Le préflight
refuse de continuer si la configuration Compose ne fournit pas de mot de passe.
L'absence de ce secret est le blocage de la validation complète dans cet
environnement.

Après configuration du secret local, exécuter depuis la racine :

```bash
./scripts/demo_end_to_end.sh
```

Le script attribue un port PostgreSQL hôte libre si nécessaire. Il démarre
Kafka et PostgreSQL en attendant leur healthcheck, applique les migrations,
crée les topics manquants sans effacer ceux existants, puis utilise un groupe
Kafka dédié à TMGROUP-26. Il attend que le consumer soit `Stable` avant chaque
publication, consomme 20 événements à chaque rejeu et contrôle le nombre de
lignes et d'identifiants distincts dans PostgreSQL. Il publie ensuite un
événement explicitement invalide portant le marqueur
`TMGROUP-26-invalid-demo` et vérifie sa présence dans `anomalies`.

La fin de la recette exécute le DAG Airflow en mode hors ligne, exporte le
modèle vers `models/edge.joblib`, démarre temporairement FastAPI et Streamlit,
compare l'inférence locale à l'API, vérifie une entrée invalide et mesure les
ressources de l'artefact et de l'inférence. Les processus temporaires et le
répertoire de travail sont nettoyés à la sortie; les services et volumes
Docker persistants ne sont pas supprimés. Un échec obligatoire entraîne un
code de sortie non nul.

Si l'exécution est interrompue au préflight, ne pas interpréter le résultat
comme un rejeu Kafka ou une migration réussis. Une fois la variable locale
configurée, relancer le script entier : le groupe dédié et les identifiants
d'événement rendent les rejeux réexécutables sans créer de doublons. Ne pas
employer `docker compose down -v`.

Après un parcours qui a réellement réussi, la requête exécutée par le script
pour contrôler le lot est :

```bash
docker compose --profile data-pipeline exec -T postgres sh -lc \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT COUNT(*), COUNT(DISTINCT event_id) FROM weather_measurements WHERE latitude = 30.3342 AND longitude = -9.4972 AND observation_date BETWEEN DATE '\''2021-01-01'\'' AND DATE '\''2021-01-20'\'';"'
```

Le résultat attendu est `20|20`; ce résultat n'a pas été obtenu dans cette
session, car le préflight secret arrête la recette avant la migration.

## Résultats ML et MLflow

La cible est `net_irrigation_proxy_mm_day`, un proxy agronomique TMGROUP-18 en
mm/jour. Les features sont causales pour l'horizon J+1, avec prétraitement
ajusté sur l'entraînement seulement. Les scores ci-dessous sont les scores de
validation 2024 consignés dans `run_metrics.json` :

| Modèle / référence | MAE (mm/jour) | RMSE (mm/jour) |
|---|---:|---:|
| Persistance | 0,172174 | 0,393128 |
| Régression linéaire | 0,635970 | 0,955291 |
| Random Forest | 0,178861 | 0,383115 |
| Gradient Boosting | 0,319607 | 0,513294 |

La règle TMGROUP-20 choisit la plus faible MAE parmi les candidats ML, ce qui
retient Random Forest (seed 42). La référence de persistance a une MAE
légèrement meilleure; le choix du modèle n'est donc pas présenté comme une
supériorité sur toutes les métriques. Le split 2025 reste réservé et ses
résultats ne sont pas utilisés pour sélectionner le modèle dans cette recette.
L'identité du générateur du proxy, qui aurait une erreur nulle par construction,
n'est pas une prévision et n'est pas comparée comme un modèle opérationnel.

Le Tracking contient trois runs terminés (Linear Regression, Random Forest,
Gradient Boosting) et leurs paramètres, métriques et artefacts. Le script
contrôle le SHA-256 du dataset, les statuts des runs et la cohérence du modèle
Random Forest suivi avec le modèle local. Les versions `READY` observées dans
le Model Registry sont expérimentales; aucun champion de production n'est
revendiqué. Aucun numéro de version Registry n'est substitué à la version du
modèle local utilisée par l'API.

## Inférence Edge et ressources mesurées

Le modèle local exporté mesure **479 855 octets**. La version annoncée par
FastAPI est `local-5d659f935a76-42`. Sur l'exemple API testé, la réponse a
fourni `4.776094687858295 mm/jour`, horizon `1`, et un modèle prêt; une entrée
incomplète a reçu HTTP 422. L'inférence locale via le client de test a aussi
été effectuée avec les connexions réseau bloquées : aucune dépendance au
Tracking, Registry, Kafka ou PostgreSQL n'est requise pendant la prédiction.

Mesures réelles du benchmark local, 200 prédictions après échauffement :

| Chemin | Médiane | P95 | CPU par prédiction | RSS max échantillonnée |
|---|---:|---:|---:|---:|
| Modèle local | 17,690 ms | 31,828 ms | 20,05 ms | 221,32 Mio |
| API ASGI | 21,038 ms | 25,496 ms | 21,8 ms | 227,86 Mio |

Le RSS concerne le processus Python complet. Ces mesures caractérisent le PC
Linux x86-64 de cette session et ne garantissent pas la latence ni la mémoire
d'une carte Edge. Aucun accélérateur, quantification ou matériel embarqué
dédié n'a été évalué.

## Utilisation du dashboard

Les six vues déjà présentes ont été rendues par `AppTest` : vue générale,
visualisation des données, prédiction IA, DataOps Monitoring, Model Monitoring,
qualité des données et capteurs. Le serveur Streamlit a également répondu sur
son healthcheck et sur la page principale. La prédiction locale et l'appel
FastAPI ont été comparés sur les mêmes features pour J=2025-06-05; chacun a
retourné 5,660269845673837 mm/jour pour J+1, sans écart. Cela vérifie la
cohérence de ces deux chemins et non la qualité terrain de la cible.

Après installation de l'extra dashboard, le lancement manuel est :

```bash
MODEL_PATH=models/irrigation_proxy/selected_model.joblib \
MODEL_METADATA_PATH=models/irrigation_proxy/run_metrics.json \
HISTORICAL_DATA_PATH=datasets/tmg14/weather_2021_2025.csv \
EDGE_API_URL=http://127.0.0.1:8000 \
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
DATAOPS_REPORTS_PATH=data/airflow/output/reports/irrigation_daily_dataops \
  .venv/bin/python -m streamlit run dashboard/app.py
```

Ouvrir <http://localhost:8501>. En mode démonstration, démarrer séparément
l'API FastAPI avec le même `models/edge.joblib` exporté pour la comparaison
Edge :

```bash
IRRIGATION_EDGE_MODEL=models/edge.joblib \
  .venv/bin/python -m uvicorn irrigation_edge_ai.edge_api:create_app \
  --factory --host 127.0.0.1 --port 8000
```

Si une source ou un service manque, diagnostiquer l'erreur affichée; aucune
donnée fictive ne doit la masquer.

## Tests, Jenkins et reproductibilité

Résultats exécutés sur cette branche :

| Commande | Résultat |
|---|---|
| `python -m ruff check src tests dashboard` | Réussi, `All checks passed!` |
| `python -m pytest -q tests` | 118 collectés : 114 réussis, 0 échec, 4 ignorés; 2 avertissements de dépendances |
| `python -m unittest discover -s tests -v` | 118 tests, 0 échec, 4 ignorés |
| `docker compose config --quiet` et validations des profils `data-pipeline`, `airflow`, `mlops`, `dashboard` | Réussis |
| `bash -n scripts/demo_end_to_end.sh` et `git diff --check` | Réussis |
| `docker compose ps` | Kafka et PostgreSQL métier healthy, MLflow healthy; Airflow running mais unhealthy |
| Build Jenkins | Non lancé : contrôleur non disponible dans cette session |

Les tests ignorés sont les tests d'intégration Airflow/MLflow/Registry, qui
exigent leurs images, services ou variables opt-in. Le test Airflow a toutefois
été exécuté séparément en CLI dans l'image épinglée et a réussi pour le cache
du 2025-11-12; cela ne rend pas l'interface Airflow healthy. Les deux
avertissements Pytest concernent la dépréciation Starlette/httpx et SQLAlchemy
`noload`.

## Critères Jira

| Critère | Statut | Motif |
|---|---|---|
| Données historiques Open-Meteo / ERA5 et qualité | **VALIDÉ** | Dataset et checksum vérifiés; pas de collecte temps réel |
| Topics Kafka et disponibilité des services | **VALIDÉ** | Kafka healthy, les trois topics existent |
| Rejeu de 20 événements, transformation et persistance PostgreSQL | **NON VALIDÉ** | Secret PostgreSQL absent; aucune preuve de données produites par TMGROUP-26 |
| Rejeu idempotent et test de l'anomalie | **NON VALIDÉ** | Dépendent du rejeu PostgreSQL bloqué |
| DAG Airflow, données historiques en cache et rapport | **VALIDÉ** | Exécution CLI réelle pour 2025-11-12 avec rapport `SUCCESS` |
| UI Airflow, backfill et alertes avancées | **NON VALIDÉ** | UI unhealthy; fonctionnalités avancées non testées |
| Modèles, split temporel, seed et MAE/RMSE | **VALIDÉ** | Métriques de validation 2024 consignées; cible explicitement proxy |
| MLflow Tracking et cohérence du modèle exporté | **VALIDÉ** | Trois runs et artefact local cohérents; Registry de production non établi |
| API Edge, horizon J+1, unité et entrée invalide | **VALIDÉ** | HTTP réel 200/422; prédiction locale hors réseau vérifiée |
| CPU, RAM, latence et taille de l'artefact | **VALIDÉ** | Benchmark mesuré sur hôte Linux, pas sur carte Edge |
| Dashboard et vues existantes | **VALIDÉ** | Six vues, page HTTP et comparaison local/API contrôlées |
| Chaîne intégrée complète sur événements météo effectivement persistés | **NON VALIDÉ** | Bloquée par la configuration d'accès PostgreSQL |
| Entraînement automatique Airflow → Registry, alertes/backfills avancés | **HORS PÉRIMÈTRE MVP** | Les limites et le comportement non intégré sont explicités |
| Build Jenkins | **NON VALIDÉ** | Aucun build observable dans cette session |

## Procédure de soutenance

1. Vérifier la mémoire avec `free -h`, démarrer MLflow avec le profil `mlops`
   et confirmer son healthcheck.
2. S'assurer que `.env` contient le secret PostgreSQL déjà associé au volume,
   sans le modifier ni le partager.
3. Lancer `./scripts/demo_end_to_end.sh`; présenter les compteurs SQL après les
   deux rejeux, le marqueur d'anomalie, le rapport Airflow et les métriques du
   modèle uniquement si ces étapes ont réellement réussi.
4. Afficher `/health`, envoyer un exemple valide à `/predict`, puis une
   entrée incomplète; présenter version, unité, horizon et mesures Edge.
5. Ouvrir Streamlit, montrer les six vues et comparer les prédictions locales
   et API pour une même entrée.
6. Terminer en rappelant que le dataset est une réanalyse historique, que la
   cible est un proxy, que l'UI Airflow/Jenkins et l'intégration Kafka/Postgres
   restent à vérifier si leur blocage persiste, et qu'aucune donnée temps réel
   ni précision agronomique terrain n'est revendiquée.

Ne pas annoncer la démonstration complète comme réussie tant que le rejeu,
l'idempotence et l'anomalie ne sont pas observés après configuration du secret
PostgreSQL local.
