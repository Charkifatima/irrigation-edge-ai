# TMGROUP-40 — DAG quotidien Airflow DataOps

## Objectif et architecture

`irrigation_daily_dataops` prépare chaque jour à 06:00, heure de Casablanca,
une ligne de features pour prévoir J+1. Il ne lance aucun entraînement et
n'écrit pas dans les tables métier TMGROUP-39.

```text
verify_weather_source
        ↓
load_weather_data
        ↓
check_weather_quality
        ↓
clean_weather_data
        ↓
build_weather_features
        ↓
save_prepared_dataset
        ↓
write_execution_report (ALL_DONE; fait échouer le DAG après le rapport si nécessaire)
```

| Tâche | Rôle |
|---|---|
| `verify_weather_source` | Appelle le collecteur TMGROUP-13 pour les 8 jours jusqu'à la date d'émission J. Le mode en ligne télécharge et vérifie le cache; le mode hors ligne exige le cache correspondant exactement à la période et aux coordonnées. Enregistre l'heure réelle de début du traitement, distincte de la date logique Airflow. |
| `load_weather_data` | Contrôle le schéma CSV, la période complète, la provenance, les unités et le checksum SHA-256 de la réponse brute. |
| `check_weather_quality` | Réutilise les règles TMGROUP-39 : mesures numériques et finies, températures ordonnées, humidité [0,100], précipitations et autres cumuls non négatifs, humidité horaire complète, dates quotidiennes uniques et ordonnées. Une ligne invalide fait échouer la tâche avec son motif. |
| `clean_weather_data` | Projette les mesures validées sur le schéma numérique consommé par TMGROUP-16; les contrôles d'historique TMGROUP-15 ne sont pas appelés, car leur script traite un fichier complet avec chemins fixes. |
| `build_weather_features` | Réutilise `build_weather_features()` de TMGROUP-16 avec cutoff météo J. Les données après J sont refusées; la ligne vise explicitement J+1. |
| `save_prepared_dataset` | Écrit atomiquement une ligne CSV sous `data/airflow/output/datasets/weather_features_<J>.csv`. Rejouer J remplace le même fichier, sans doublon. |
| `write_execution_report` | S'exécute avec `ALL_DONE` et sans retry pour écrire le rapport même après un échec. Si une tâche essentielle a échoué, la tâche du rapport échoue ensuite explicitement : le DagRun reste `failed` et le CLI retourne un code non nul. |

Les fonctions métier sont dans `src/irrigation_edge_ai/daily_dataops.py`;
le DAG Airflow se trouve dans `dags/irrigation_daily_dataops.py`.
TMGROUP-17 reste dédié aux splits temporels et à l'ajustement du prétraitement
pour l'entraînement; ce DAG s'arrête aux features météo et ne sert ni ne
réentraîne un modèle.

## Architecture Docker et ressources

Depuis TMGROUP-41, le service Airflow est construit à partir de l'image
officielle avec un environnement Python séparé pour le backfill PostgreSQL.
Le DAG quotidien conserve son comportement sans écriture métier par défaut.
Voir [intégration TMGROUP-41](TMGROUP-41-airflow-integration.md).

Le profil facultatif `airflow` ajoute :

- Airflow 2.10.5 avec Python 3.11, `SequentialExecutor`, un scheduler, un
  worker web, une tâche active et un run actif au maximum. Le conteneur est
  plafonné à 768 Mio, 1 CPU et 128 processus.
- `airflow-postgres`, une base PostgreSQL 16 séparée pour les métadonnées,
  plafonnée à 384 Mio et 0,5 CPU. Son volume `airflow_metadata_data` et son
  réseau interne `airflow_metadata` sont distincts de PostgreSQL métier et de
  `postgres_data`. Le service n'est pas publié sur l'hôte.
- L'interface Airflow est publiée uniquement sur `127.0.0.1:8080`. Le cache
  météo et les CSV/rapports sont persistés sous `data/airflow/`; les logs
  Airflow utilisent `airflow_logs`.
- Les fichiers météo, features et rapports sont écrits atomiquement en mode
  `0644` : lecture seule pour les autres comptes, sans droit d'écriture
  global. Ils ne contiennent que des données météo publiques et des métadonnées
  de traitement, pas d'identifiants.

Kafka, MLflow et le PostgreSQL métier ne sont pas démarrés par les commandes
ci-dessous. L'API Open-Meteo reste accessible par le réseau Compose par défaut;
la base des métadonnées n'est attachée qu'au réseau privé de l'Airflow.
Les plafonds Airflow configurés totalisent 1 152 Mio, sans compter le moteur
Docker ni les autres services. Vérifier la mémoire disponible avec `free -h`
et `docker stats` avant de démarrer; ne pas lancer Airflow si la machine n'a
pas de marge suffisante. Ne jamais utiliser `docker compose down -v`.

## Configuration et démarrage sélectif sous Ubuntu

Prérequis : Docker Engine avec Compose v2, Python 3.11 pour les tests locaux,
et accès réseau pour le premier téléchargement de l'image Airflow. Les
coordonnées Airflow par défaut sont le point pilote de démonstration
d'Aït Melloul documenté dans TMGROUP-14 (30.3342, -9.4972; grille météo
retournée 30.25, -9.50). Ce point régional n'est pas une parcelle agricole
validée. Modifier `WEATHER_LATITUDE` et `WEATHER_LONGITUDE` dans `.env` pour
un autre emplacement. Le collecteur météo générique conserve son défaut de
démonstration Casablanca.

Créer ou compléter `.env` local (ignoré par Git) sans remplacer les secrets
déjà présents. Le script ajoute seulement les variables manquantes, valide la
clé Fernet existante sans l'afficher, et restreint le fichier au propriétaire :

```bash
python3 - <<'PY'
import base64
import os
from pathlib import Path
import secrets

env_path = Path(".env")
original = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
values = {}
for line in original.splitlines():
    name, separator, value = line.partition("=")
    if separator:
        values[name.strip()] = value.strip().strip("\"'")

fernet_key = values.get("AIRFLOW_FERNET_KEY")
if fernet_key:
    try:
        decoded_key = base64.b64decode(
            fernet_key.encode(),
            altchars=b"-_",
            validate=True,
        )
        valid_key = (
            len(decoded_key) == 32
            and base64.urlsafe_b64encode(decoded_key).decode("ascii") == fernet_key
        )
    except (ValueError, base64.binascii.Error):
        valid_key = False
    if not valid_key:
        raise SystemExit("AIRFLOW_FERNET_KEY is invalid; existing value was preserved.")

missing = {}
if not values.get("AIRFLOW_DB_PASSWORD"):
    missing["AIRFLOW_DB_PASSWORD"] = secrets.token_hex(32)
if not values.get("AIRFLOW_WEBSERVER_SECRET_KEY"):
    missing["AIRFLOW_WEBSERVER_SECRET_KEY"] = secrets.token_urlsafe(32)
if not fernet_key:
    missing["AIRFLOW_FERNET_KEY"] = base64.urlsafe_b64encode(
        secrets.token_bytes(32)
    ).decode("ascii")

if missing:
    descriptor = os.open(
        env_path,
        os.O_WRONLY | os.O_CREAT | os.O_APPEND,
        0o600,
    )
    with os.fdopen(descriptor, "a", encoding="utf-8") as env_file:
        if original and not original.endswith("\n"):
            env_file.write("\n")
        for name, value in missing.items():
            env_file.write(f"{name}={value}\n")
os.chmod(env_path, 0o600)
print("Airflow local variables are ready; secret values were not displayed.")
PY
mkdir -p data/airflow/cache data/airflow/output
docker compose --profile airflow config --quiet
docker compose build dev
docker compose --profile airflow build airflow
```

Vérifier la mémoire, puis démarrer uniquement Airflow et sa base de métadonnées :

```bash
free -h
docker stats --no-stream
docker compose --profile airflow up -d --wait airflow-postgres airflow
docker compose --profile airflow ps
curl --fail http://127.0.0.1:8080/health
```

`airflow standalone` initialise la base et crée un compte local; consulter les
logs Airflow pour les identifiants générés et ne pas les publier :

```bash
docker compose --profile airflow logs --tail=100 airflow
```

Le DagBag charge le DAG; pour consulter son état et déclencher un run avec une
date explicite :

```bash
docker compose --profile airflow exec airflow \
  airflow dags list | grep irrigation_daily_dataops
docker compose --profile airflow exec airflow \
  airflow dags trigger irrigation_daily_dataops \
  --conf '{"issue_date":"2025-11-11","offline":false}'
```

`issue_date` représente J, date de l'observation la plus récente utilisée pour
produire la cible J+1. Sans cette option, Airflow la déduit de la fin de
l'intervalle de données local. Remplacer `offline` par `true` pour rejouer
uniquement un cache exact, sans appel réseau. Pour contrôler le DAG dans
l'interface, ouvrir <http://127.0.0.1:8080>.

## Reprise, échec et doublons

Un run en échec reste rouge dans Airflow; les tâches font au plus une reprise,
avec un délai de deux minutes et une limite de dix minutes par tâche. Les
runs concurrents sont interdits. Airflow peut reprendre une tâche depuis son
interface ou un opérateur peut déclencher le même `issue_date` à nouveau.

Pour forcer un échec source contrôlé, utiliser une date sans cache avec
`offline:true`; l'erreur « Cache absent » est visible dans la tâche, les logs et
le bilan JSON. Corriger la cause puis relancer le même J. Le CSV de features
est remplacé atomiquement; chaque run conserve son propre bilan JSON :

```bash
docker compose --profile airflow logs --tail=100 airflow
docker compose --profile airflow exec airflow \
  airflow dags trigger irrigation_daily_dataops \
  --conf '{"issue_date":"2025-11-11","offline":true}'
```

Les fichiers produits sont :

- `data/airflow/cache/` : réponses brutes et caches vérifiés Open-Meteo.
- `data/airflow/output/datasets/weather_features_<J>.csv` : une ligne de
  features par date d'émission J, cible J+1.
- `data/airflow/output/reports/irrigation_daily_dataops/` : un bilan JSON par
  run; les échecs de tâches sont également journalisés dans les logs Airflow.

Les écritures atomiques remplacent aussi les fichiers historiques en mode
`0644` lors du prochain run qui produit ces artefacts. Pour corriger
immédiatement les fichiers déjà créés en mode `0600`, utiliser uniquement sur
les sorties météo non sensibles du DAG :

```bash
sudo find data/airflow/cache data/airflow/output -type f \
  \( -name '*.csv' -o -name '*.json' \) -exec chmod 0644 {} +
```

Cette commande n'ouvre pas le droit d'écriture aux autres comptes et ne touche
ni aux volumes Docker, ni aux données PostgreSQL, ni aux artefacts MLflow. Le
`sudo` est nécessaire si les anciens fichiers appartiennent à l'UID du
conteneur Airflow et que le compte Ubuntu courant n'en est pas le propriétaire.

Arrêt sans supprimer les données persistantes :

```bash
docker compose --profile airflow stop airflow airflow-postgres
```

## Tests

Les tests unitaires ne nécessitent ni Airflow ni service externe. Sur Python
3.11, depuis la racine du dépôt :

```bash
PYTHONPATH=src python3.11 -m unittest discover -s tests -p 'test_daily_dataops.py' -v
```

Le test Airflow d'import et d'exécution utilise `DagBag` et `dag.test()` dans
l'image officielle et simule la réponse API; il vérifie le rejeu hors ligne,
l'écriture idempotente du CSV et l'échec contrôlé en l'absence de cache :

```bash
docker compose --profile airflow run --rm --no-deps airflow \
  python -m unittest discover -s /opt/airflow/tests \
  -p 'test_airflow_dag.py' -v
```

Contrôles de qualité du dépôt :

```bash
PYTHONPATH=src python3.11 -m unittest discover -s tests -v
.venv/bin/ruff check src tests
.venv/bin/python -m pytest -q tests
docker compose --profile airflow config --quiet
```

## Tests et résultats opérationnels

- Python 3.14.4, Pytest complet : `95 passed, 4 skipped, 1 warning`.
  L'avertissement SQLAlchemy `noload` est émis par le test Model Registry
  existant.
- Python 3.14.4, suite unittest complète : `Ran 99 tests`, `OK (skipped=4)`.
- Python 3.11.18 : les tests ciblés `test_daily_dataops.py` (8) et
  `test_weather_collect.py` (10) ont réussi.
- Ruff : `All checks passed!`.
- `docker compose config --quiet` et
  `docker compose --profile airflow config --quiet` ont réussi; ces commandes
  n'ont démarré aucun service Compose.
- Intégration dans l'image Airflow 2.10.5 / Python 3.11 : `1 test passed` en
  149,239 s, dans un conteneur éphémère avec réseau désactivé, SQLite temporaire
  et montages du dépôt en lecture seule. Le test couvre un run en ligne simulé,
  un rejeu hors ligne avec cache, puis le cas `issue_date=2025-10-01`,
  `offline=true`, cache absent. Il vérifie l'absence d'appel réseau,
  `DagRun.state == failed`, le rapport `FAILED` avec tâche/exception/date/durée
  et le code non nul de `airflow dags test`.
- Le test Airflow reste ignoré dans Pytest/unittest sur l'hôte sans Airflow;
  il a été exécuté séparément dans l'image épinglée ci-dessus.
- Exécution réelle rapportée par l'opératrice sur Ubuntu 8 Go : le premier run
  en ligne s'est terminé en `SUCCESS`, avec 8 observations traitées,
  0 rejetée et 1 ligne de features enregistrée. Le rejeu du même lot en mode
  hors ligne s'est aussi terminé en `SUCCESS`; son SHA-256 est identique et
  aucune ligne supplémentaire n'a été créée.
- Les identifiants de run, horodatages, logs Airflow et mesures RAM des deux
  exécutions n'ont pas été fournis avec cette confirmation; ils ne sont donc
  pas inventés ici. La durée du bilan JSON est calculée depuis l'horodatage
  réel de démarrage de la première tâche, jamais depuis la date logique du DAG.
- La clé Fernet est présente dans `.env` local, ignoré par Git et en mode
  `0600`; les valeurs existantes de mot de passe PostgreSQL Airflow et de clé
  web ont été préservées. Aucune valeur secrète n'est inscrite dans le dépôt
  ou affichée.
- Les cinq CSV/JSON Airflow déjà présents dans ce checkout restent en mode
  `0600`, propriété de l'UID conteneur `50000`. Leur chmod a été refusé par
  l'environnement (`sudo` non interactif indisponible). Les nouveaux fichiers
  seront en `0644`; exécuter la commande `sudo find` de la section précédente
  une fois pour réparer les artefacts existants.
- La référence de zone vient du snapshot TMGROUP-14 (Souss-Massa, point pilote
  d'Aït Melloul); elle reste une coordonnée de démonstration de la région,
  pas une localisation de parcelle mesurée.
