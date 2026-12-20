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

Le dernier lancement consigné dans `/tmp/tmg26-demo.log` s'est terminé avec le
code de retour **0**. Il a validé le rejeu et la consommation Kafka, le contrôle
SQL PostgreSQL, le run Airflow hors ligne, l'export et la prédiction Edge, puis
le healthcheck HTTP du dashboard. Le mot de passe PostgreSQL existant était
configuré localement; sa valeur n'est ni reproduite ni demandée ici. Les
rejeux ont rencontré les 20 observations comme doublons déjà présents en base :
le log ne permet donc pas d'attribuer leur insertion initiale à ce lancement.
Le marqueur d'anomalie a été retrouvé dans le topic, mais le log ne prouve pas
qu'il a été injecté pendant ce lancement plutôt que lors d'un précédent.

| Composant | Test effectué | Résultat observé | Preuve | Limite |
|---|---|---|---|---|
| Données météo | `python scripts/validate_tmg14.py` | **VALIDÉ** — 1 826 jours, du 2021-01-01 au 2025-12-31, aucun trou de date, doublon ou champ météo manquant | SHA-256 `5d659f935a76dd03627d75345395aa0408e4a1a4c90a60e10241a67ddb3bf7d1` | ERA5 est une réanalyse sur grille, pas une mesure de parcelle |
| Kafka | Envoi et consommation de deux lots de 20 événements | **VALIDÉ** — 20 messages envoyés puis consommés pour chaque rejeu | `/tmp/tmg26-demo.log`, compteurs du producteur et du consumer | Source historique; le consommateur a reconnu les 20 messages comme doublons déjà persistés |
| Consumer / PostgreSQL | Migration, deux rejeux, idempotence et requête SQL | **VALIDÉ AVEC RÉSERVE** — PostgreSQL `total=20`, `event_id distincts=20`; aucun doublon ajouté | `/tmp/tmg26-demo.log`, `PostgreSQL: total=20, event_id distincts=20 après deux rejeux.` | Les 20 événements ont été rapportés comme doublons lors des deux passes; leur insertion initiale est antérieure ou non attribuable à ce lancement |
| Anomalies | Recherche du marqueur de test dans `anomalies` | **PARTIEL** — `TMGROUP-26-invalid-demo` retrouvé | `/tmp/tmg26-demo.log`, vérification du marqueur | Le journal n'indique pas une nouvelle injection pendant ce run; l'origine du marqueur n'est pas établie |
| Airflow | Chargement du DAG et exécution CLI hors ligne pour J=2025-11-12 | **PARTIEL** — statut réel `SUCCESS`, 8 observations traitées/nettoyées, 0 rejetée, 1 ligne de features, 0,483 s | Rapport JSON `data/airflow/output/reports/irrigation_daily_dataops/2025-11-12__manual__2025-11-12T00_00_00_00_00.json`; journal du dernier run | Le dernier journal ne vérifie pas l'UI; pas de backfill ni d'alertes avancées validés |
| Modèles | Évaluation temporelle, seed et provenance | **VALIDÉ** — splits train 2021–2023 (1 094), validation 2024 (365), test réservé 2025 (364); seed 42 | `models/irrigation_proxy/run_metrics.json` | Scores contre un proxy agronomique généré, pas contre une irrigation terrain observée |
| MLflow | Runs Tracking, métriques, paramètres et artefact du modèle retenu | **VALIDÉ** — trois runs `FINISHED`; dataset et Random Forest cohérents avec l'artefact local | Runs de l'expérience `Irrigation-Proxy-Forecasting`; vérifiés par le client MLflow | Le registre observé contient des versions expérimentales `READY`; aucun alias de production n'a été observé pour les modèles interrogés |
| FastAPI / Edge | Export, `/health`, `/predict`, comparaison local/API et entrée incomplète | **VALIDÉ** — modèle `local-5d659f935a76-42`, parité export exacte sur 3 exemples; J=2025-12-31, J+1=2026-01-01, prédictions locale et API `0.0 mm/jour`, écart nul; HTTP 422 pour entrée incomplète | `/tmp/tmg26-demo.log`; artefact de 479 855 octets | Mesures sur hôte Linux x86-64, non sur une carte Edge dédiée; la valeur nulle est la sortie du proxy, pas une mesure terrain |
| Streamlit | Healthcheck et page HTTP | **VALIDÉ** — healthcheck `ok`, page disponible sur `127.0.0.1:8501` | `/tmp/tmg26-demo.log`; les six vues avaient été rendues par `AppTest` | Le dernier journal ne montre pas de nouveau rendu interactif des six vues; le dashboard n'est pas temps réel |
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

Le volume PostgreSQL métier utilise l'authentification SCRAM. Le test réussi
a utilisé la valeur existante de `POSTGRES_PASSWORD`, configurée localement
dans `.env` (ignoré par Git). Pour reproduire la recette, conserver ce secret
local et ne jamais le remplacer par une valeur inventée ni le transmettre dans
une PR, un journal ou le chat. Le préflight vérifie qu'un mot de passe est
fourni par la configuration Compose.

Avec le secret local requis configuré, exécuter depuis la racine :

```bash
./scripts/demo_end_to_end.sh
```

Le script attribue un port PostgreSQL hôte libre si nécessaire. Il démarre
Kafka et PostgreSQL en attendant leurs healthchecks, applique les migrations,
crée les topics manquants sans effacer ceux existants, puis utilise un groupe
Kafka dédié à TMGROUP-26. Il attend le groupe consumer `Stable`, envoie et
consomme 20 événements, rejoue le même lot et vérifie le compte PostgreSQL.
Au dernier run, les 20 identifiants étaient déjà en base : les deux passes les
ont tous signalés comme doublons et le compte final est resté à 20 lignes avec
20 `event_id` distincts.

Le marqueur `TMGROUP-26-invalid-demo` était présent dans `anomalies`. Le journal
ne montre pas la ligne qui serait produite lors d'une nouvelle injection;
considérer la présence du marqueur comme preuve de traçabilité, pas comme preuve
que l'événement invalide a été injecté et consommé pendant ce run.

Pour le mode non interactif, les invocations `docker compose run` du script
utilisent `-T` (sans pseudo-TTY); les appels `exec` utilisent également `-T`.
Cela permet l'exécution sans terminal alloué et les redirections vers les logs.
Docker Compose a signalé un ancien conteneur `dev-run` orphelin pendant le test;
le script ne l'a pas supprimé et n'a utilisé ni `--remove-orphans` ni la
suppression de volumes.

Les délais du consumer ont été ajustés : le temps maximal de la commande
consumer passe à 240 s et chaque interrogation de l'état du groupe dispose de
15 s (au lieu de 120 s et 3 s). Les étapes de service et les commandes de
traitement conservent leurs délais maximaux configurés. Le parcours du journal
s'est achevé avec le code de retour 0.

La fin de la recette exécute le DAG Airflow en mode hors ligne, exporte le
modèle vers `models/edge.joblib`, démarre temporairement FastAPI et Streamlit,
compare l'inférence locale à l'API, vérifie une entrée invalide et mesure les
ressources de l'artefact et de l'inférence. Les processus temporaires et le
répertoire de travail sont nettoyés à la sortie; les services et volumes
Docker persistants ne sont pas supprimés. Un échec obligatoire entraîne un
code de sortie non nul.

En cas d'échec d'une étape, corriger la cause et relancer le script entier : le
groupe dédié et les identifiants d'événement permettent de rejouer sans ajouter
de doublons. Ne pas employer `docker compose down -v`.

Après un parcours qui a réellement réussi, la requête exécutée par le script
pour contrôler le lot est :

```bash
docker compose --profile data-pipeline exec -T postgres sh -lc \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT COUNT(*), COUNT(DISTINCT event_id) FROM weather_measurements WHERE latitude = 30.3342 AND longitude = -9.4972 AND observation_date BETWEEN DATE '\''2021-01-01'\'' AND DATE '\''2021-01-20'\'';"'
```

Le résultat observé après les deux rejeux est `20|20`. Le journal montre
toutefois que les 20 observations ont été reconnues comme doublons dès la
première passe; il ne permet pas de dater leur insertion initiale.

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
| Modèle local | 14,900 ms | 27,395 ms | 17,25 ms | 220,27 Mio |
| API ASGI | 17,137 ms | 19,568 ms | 18,00 ms | 227,24 Mio |

Les 200 itérations donnent aussi une utilisation CPU de 99,37 % (modèle) et
102,22 % (API), rapportée par rapport à un cœur. Le RSS concerne le processus
Python complet. Le fichier fait 479 855 octets; parité export/rechargement
exacte sur trois exemples (`max_difference_mm_day = 0.0`). Ces mesures
caractérisent le PC Linux x86-64 de cette session et ne garantissent pas la
latence ni la mémoire d'une carte Edge. Aucun accélérateur, quantification ou
matériel embarqué dédié n'a été évalué.

## Utilisation du dashboard

Les six vues déjà présentes ont été rendues par `AppTest` : vue générale,
visualisation des données, prédiction IA, DataOps Monitoring, Model Monitoring,
qualité des données et capteurs. Le dernier run a filtré l'entrée sous le libellé
`Aït Melloul · ERA5 (30.25, -9.50)`, qui distingue la grille ERA5 retournée du
point de requête (30.3342, -9.4972). Le serveur Streamlit a répondu `ok` au
healthcheck et sa page était disponible. Pour J=2025-12-31, les prédictions
locale et FastAPI étaient toutes deux `0.0 mm/jour` pour J+1=2026-01-01,
avec un écart nul. Cette parité vérifie les deux chemins sur les mêmes features,
pas la qualité terrain de la cible.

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
| `./scripts/demo_end_to_end.sh` — journal `/tmp/tmg26-demo.log` | **Code de retour 0**; toutes les étapes obligatoires du script ont terminé |
| Services du dernier run | Kafka, PostgreSQL métier et PostgreSQL des métadonnées Airflow healthy au démarrage; MLflow healthcheck `OK` |
| Build Jenkins | Non lancé : contrôleur non disponible dans cette session |

Les tests ignorés sont les tests d'intégration Airflow/MLflow/Registry, qui
exigent leurs images, services ou variables opt-in. Le test Airflow a toutefois
été exécuté séparément en CLI dans l'image épinglée et a réussi pour le cache
du 2025-11-12. Le run CLI réussi ne valide pas l'interface Airflow, dont l'état
healthy n'a pas été vérifié par ce journal. Les deux
avertissements Pytest concernent la dépréciation Starlette/httpx et SQLAlchemy
`noload`.

## Critères Jira

| Critère | Statut | Motif |
|---|---|---|
| Données historiques Open-Meteo / ERA5 et qualité | **VALIDÉ** | Dataset et checksum vérifiés; pas de collecte temps réel |
| Topics Kafka et disponibilité des services | **VALIDÉ** | Les 20 événements ont été envoyés et consommés à chacune des deux passes |
| Rejeu, résultat PostgreSQL et déduplication | **VALIDÉ AVEC RÉSERVE** | Total SQL=20, `event_id` distincts=20; les 20 événements ont été ignorés comme doublons aux deux passes, donc leur insertion initiale n'est pas attribuable à ce run |
| Rejeu idempotent | **VALIDÉ** | Les deux passes n'ont pas ajouté de doublons; le compte est resté à 20 lignes uniques |
| Injection d'anomalie | **NON VALIDÉ** | Le marqueur est présent dans `anomalies`, mais le journal ne prouve pas une nouvelle injection pendant le run |
| DAG Airflow, données historiques en cache et rapport | **VALIDÉ** | Exécution CLI réelle pour 2025-11-12 avec rapport `SUCCESS` |
| UI Airflow, backfill et alertes avancées | **NON VALIDÉ** | Santé de l'UI non vérifiée par le dernier journal; fonctionnalités avancées non testées |
| Modèles, split temporel, seed et MAE/RMSE | **VALIDÉ** | Métriques de validation 2024 consignées; cible explicitement proxy |
| MLflow Tracking et cohérence du modèle exporté | **VALIDÉ** | Trois runs et artefact local cohérents; Registry de production non établi |
| API Edge, horizon J+1, unité et entrée invalide | **VALIDÉ** | Version cohérente, horizon J+1, unité mm/jour, entrée incomplète HTTP 422 et parité locale/API exacte sur l'exemple du dernier run |
| CPU, RAM, latence et taille de l'artefact | **VALIDÉ** | Benchmark mesuré sur hôte Linux, pas sur carte Edge |
| Dashboard et vues existantes | **VALIDÉ** | Healthcheck/page HTTP disponibles; nom Aït Melloul associé explicitement à la grille ERA5 |
| Chaîne intégrée exécutée par le script | **VALIDÉ AVEC RÉSERVE** | Le script a terminé avec code 0; provenance d'insertion des 20 lignes et injection fraîche de l'anomalie restent non établies |
| Entraînement automatique Airflow → Registry, alertes/backfills avancés | **HORS PÉRIMÈTRE MVP** | Les limites et le comportement non intégré sont explicités |
| Build Jenkins | **NON VALIDÉ** | Aucun build observable dans cette session |

## Procédure de soutenance

1. Vérifier la mémoire avec `free -h`, démarrer MLflow avec le profil `mlops`
   et confirmer son healthcheck.
2. S'assurer que `.env` contient le secret PostgreSQL déjà associé au volume,
   sans le modifier ni le partager.
3. Lancer `./scripts/demo_end_to_end.sh`; présenter les compteurs SQL après les
   deux rejeux, le rapport Airflow et les métriques du modèle. Présenter le
   marqueur d'anomalie comme trouvé, mais ne pas affirmer qu'il a été réinjecté
   pendant ce run sans preuve supplémentaire.
4. Afficher `/health`, envoyer un exemple valide à `/predict`, puis une
   entrée incomplète; présenter version, unité, horizon et mesures Edge.
5. Ouvrir Streamlit, montrer les six vues et comparer les prédictions locales
   et API pour une même entrée.
6. Terminer en rappelant que le dataset est une réanalyse historique, que la
   cible est un proxy, que l'UI Airflow et Jenkins restent à vérifier, et que
   la persistance observée provenait de données déjà présentes avant le dernier
   rejeu. Aucune donnée temps réel ni précision agronomique terrain n'est
   revendiquée.

Le script a terminé avec le code de retour 0. La chaîne de démonstration a
donc parcouru ses étapes automatisées, mais la provenance de l'insertion
initiale des lignes et l'injection fraîche de l'anomalie restent à confirmer;
ces réserves ne doivent pas être masquées par le code de retour global.
