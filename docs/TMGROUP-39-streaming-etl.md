# TMGROUP-39 — Streaming Kafka, ETL Python et PostgreSQL

## 1. Objectif

Intégrer les données météorologiques Open-Meteo dans
un pipeline de streaming léger utilisant Kafka,
Python et PostgreSQL.

## 2. Architecture

Open-Meteo API
    -> Cache CSV/JSON
    -> weather_producer.py
    -> Kafka raw_data
    -> weather_consumer.py
    -> Validation et transformation
    -> PostgreSQL weather_measurements
    -> Kafka processed_data

Les événements invalides sont envoyés vers
le topic anomalies.

## 3. Composants développés

- weather_producer.py : publication du cache météo.
- weather_validation.py : validation du schéma,
  des unités et des valeurs météorologiques.
- weather_consumer.py : consommation Kafka,
  transformation et persistance PostgreSQL.
- models.py : modèle WeatherMeasurement.
- Migration Alembic : création de weather_measurements.
- test_weather_etl.py : 13 tests automatisés.

## 4. Configuration Kafka

Trois topics :

- raw_data
- processed_data
- anomalies

La limite de processus Kafka a été augmentée
de 128 à 256 pour éviter les erreurs JVM
de création de threads.

## 5. Reproduction

Démarrer les services :

```bash
sudo docker compose --profile data-pipeline up -d --wait kafka postgres
```

Appliquer les migrations :

```bash
sudo docker compose --profile data-pipeline run --rm dev alembic upgrade head
```

Créer les topics :

```bash
for topic in raw_data processed_data anomalies; do
  sudo docker compose --profile data-pipeline exec -T kafka \
    /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server localhost:9092 \
    --create --if-not-exists \
    --topic "$topic" \
    --partitions 1 \
    --replication-factor 1
done
```

Collecter les données d'Aït Melloul :

```bash
PYTHONPATH=src python3 -m irrigation_edge_ai.weather_collect \
  --latitude 30.3342 \
  --longitude -9.4972 \
  --start-date 2024-06-01 \
  --end-date 2024-06-30
```

Préparer les permissions :

```bash
CACHE=data/raw/open_meteo/open-meteo-8b69052f3117ecca
chmod a+r "$CACHE/weather.csv" "$CACHE/metadata.json"
```

Publier les observations :

```bash
sudo docker compose --profile data-pipeline run --rm \
  -v "$PWD/data/raw:/app/data/raw:ro" \
  dev python -m irrigation_edge_ai.weather_producer \
  --csv /app/data/raw/open_meteo/open-meteo-8b69052f3117ecca/weather.csv \
  --interval 0.5
```

Consommer les observations :

```bash
sudo docker compose --profile data-pipeline run --rm \
  dev python -m irrigation_edge_ai.weather_consumer \
  --max-messages 30
```

Vérifier PostgreSQL :

```bash
sudo docker compose --profile data-pipeline exec postgres \
  psql -U irrigation_user -d irrigation_db \
  -c "SELECT latitude, longitude, COUNT(*) FROM weather_measurements GROUP BY latitude, longitude;"
```

## 6. Transformation ETL

Le déficit climatique simplifié est calculé par :

D = max(0, ET0 - précipitations)

Unité : mm/jour.

Les valeurs manquantes, les unités incorrectes
et les mesures incohérentes sont rejetées.

## 7. Idempotence et reprise

Chaque événement possède un identifiant SHA-256
stable construit à partir de son identité métier.

PostgreSQL utilise event_id comme clé primaire.

ON CONFLICT DO NOTHING empêche les doublons.

Les offsets Kafka sont confirmés après persistance
et publication du résultat.

La livraison Kafka est de type at-least-once.
Des doublons peuvent subsister dans processed_data.

## 8. Résultats des tests — 09/12/2026

- Casablanca : 30 observations.
- Aït Melloul : 30 observations.
- Total PostgreSQL : 60 observations uniques.
- Rejeu de 30 événements sans doublons.
- Reprise après arrêt normal : 10 + 20 messages.
- Routage d'un événement invalide vers anomalies.
- Conservation des données après redémarrage du PC.
- 45 tests exécutés.
- 44 tests réussis.
- 0 échec.
- 1 test MLflow ignoré.

Commande de test :

```bash
sudo docker compose --profile data-pipeline run --rm \
  dev python -m unittest discover -s tests -v
```

## 9. Interfaces d'intégration

TMGROUP-40 — Airflow :
La table weather_measurements constitue une source
pour les traitements batch et le backfill.

TMGROUP-44 — Dashboard :
Les topics processed_data et anomalies ainsi que
la table weather_measurements constituent des
sources possibles pour les indicateurs.

L'intégration effective reste à vérifier.

## 10. Limites

- Données issues des réanalyses ERA5 via Open-Meteo.
- Rejeu du cache historique, pas de capteurs terrain
  en temps réel.
- Le déficit climatique n'est pas une prescription
  automatique d'irrigation.
- La reprise après arrêt brutal du consommateur
  a été validée le 09/12/2026 en environnement local.
- La persistance Kafka après migration et recréation
  du conteneur a été validée le 09/12/2026.

## Validation complémentaire du 09/12/2026

### Reprise après interruption brutale du consommateur

- Arrêt brutal du consommateur avec docker kill.
- Publication de 30 événements pendant son indisponibilité.
- Offset avant reprise : 121.
- Dernier offset disponible : 151.
- LAG avant reprise : 30.
- Redémarrage du consommateur et traitement des 30 messages.
- Offset final : 151.
- LAG final : 0.
- PostgreSQL : 60 observations, 60 identifiants uniques.
- Aucun doublon supplémentaire.

Résultat : test de reprise après indisponibilité validé.

### Correction de la persistance Kafka

Problème identifié :
Kafka utilisait /tmp/kafka-logs alors que le volume
permanent était monté sur /var/lib/kafka/data.

Correction :
- Arrêt propre du broker Kafka.
- Sauvegarde locale de 3,5 Mo.
- Migration des données et métadonnées vers le volume permanent.
- Configuration de KAFKA_LOG_DIRS dans compose.yaml.
- Recréation du conteneur Kafka.

Résultats après recréation :
- Kafka et PostgreSQL healthy.
- Répertoire Kafka : /var/lib/kafka/data.
- Conservation des trois topics métier.
- CURRENT-OFFSET : 151.
- LOG-END-OFFSET : 151.
- LAG : 0.
- PostgreSQL : 60 observations uniques.

Résultat : persistance après migration et recréation validée.

### Limites restantes

- Timeout intermittent de la commande de consultation des offsets.
- Consultation réussie avec kafka:9092, mais stabilité à confirmer.
- Interruption au milieu d'une transaction PostgreSQL non testée.
- Intégration Airflow et dashboard à vérifier.
- Revue de la Pull Request par l'équipe nécessaire.

## Validation finale — 10/12/2026

- Synchronisation avec origin/main sans conflit.
- Reconstruction de l'image Docker dev réussie.
- 65 tests : 64 réussis, 0 erreur, 1 ignoré (MLflow).
- Durée des tests : 4,270 secondes.
- Kafka et PostgreSQL opérationnels.
- Rejeu de 30 observations historiques d'Aït Melloul.
- 30 messages traités et 30 doublons ignorés.
- PostgreSQL : 65 observations, 65 identifiants uniques.
- Correction du comptage des insertions avec RETURNING.
- Validation du mécanisme SQL sur une table temporaire.

### Commande de reproduction des tests

```bash
sudo docker compose --profile data-pipeline up -d --wait kafka postgres

sudo docker compose --profile data-pipeline run --rm \
  -v "$PWD/datasets:/app/datasets:ro" \
  -v "$PWD/scripts:/app/scripts:ro" \
  dev python -m unittest discover -s tests -v
```

### Intégrations restantes

- Liaison avec le DAG Airflow TMGROUP-40.
- Liaison avec le dashboard TMGROUP-44.
- Revue de la pull request par un membre de l'équipe.

Les données utilisées sont historiques et rejouées depuis
le cache Open-Meteo, et non des mesures terrain en temps réel.
