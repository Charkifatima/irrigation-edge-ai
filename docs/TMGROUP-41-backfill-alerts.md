# TMGROUP-41 — Backfill, disponibilité et alertes

## Objectif

Garantir la disponibilité et la complétude des données
météorologiques, permettre leur retraitement par dates
et déclencher une alerte en cas d'échec.

## Fonctionnalités réalisées

- Backfill paramétré par dates.
- Validation des observations météorologiques.
- Contrôle de disponibilité du cache.
- Attente bornée avec timeout configurable.
- Contrôle de complétude par identifiants attendus.
- Persistance PostgreSQL idempotente.
- Callback d'échec compatible avec Airflow.
- Envoi d'alertes SMTP.
- Correction du compteur d'insertion avec RETURNING.

## Reproduction

Démarrer les services :

    sudo docker compose --profile data-pipeline up -d --wait

Appliquer les migrations :

    sudo docker compose --profile data-pipeline run --rm dev alembic upgrade head

Collecter les observations :

    PYTHONPATH=src python3 -m irrigation_edge_ai.weather_collect \
      --latitude 30.3342 --longitude -9.4972 \
      --start-date 2024-07-04 --end-date 2024-07-05

Préparer le cache :

    CACHE=data/raw/open_meteo/open-meteo-bcbd8a9193b73a73
    chmod a+r "$CACHE/metadata.json" "$CACHE/weather.csv"

Exécuter le backfill :

    sudo docker compose --profile data-pipeline run --rm \
      -v "$PWD/data/raw:/app/data/raw:ro" \
      dev python -m irrigation_edge_ai.weather_backfill \
      --csv "/app/$CACHE/weather.csv" \
      --start-date 2024-07-04 \
      --end-date 2024-07-05 \
      --timeout 10

Relancer la même commande pour vérifier l'idempotence.

## Résultats observés le 09/12/2026

| Test | Résultat |
|---|---|
| Premier backfill après correction | 2 insertions |
| Rejeu | 0 insertion, 2 doublons ignorés |
| Complétude | 100 % du lot attendu |
| PostgreSQL | 65 observations, 65 identifiants uniques |
| Données absentes | Timeout et code de sortie 1 |
| Alerte SMTP locale | 1 email reçu |
| Tests unitaires | 56 réussis, 1 ignoré |
| Durée des tests | 2,386 secondes |

## Configuration SMTP

Variables d'environnement disponibles :

- SMTP_HOST : adresse du serveur SMTP.
- SMTP_PORT : port SMTP.
- SMTP_FROM : adresse de l'expéditeur.
- SMTP_TO : adresse du destinataire.

Configuration locale de test :

- Hôte : localhost
- Port : 1025
- Expéditeur : pipeline@example.test
- Destinataire : admin@example.test

Le serveur SMTP temporaire utilisé pour la validation
fonctionne sous Python 3.11.

Aucun email externe n'a été envoyé.

Un envoi réel nécessitera une configuration sécurisée,
notamment TLS et authentification selon le serveur retenu.

## Tests

    sudo docker compose --profile data-pipeline run --rm \
      dev python -m unittest discover -s tests -v

Douze nouveaux tests ont été ajoutés.

## Limites et dépendances

- Le backfill écrit directement dans PostgreSQL.
- Le callback Airflow a été testé indépendamment du DAG.
- L'intégration au DAG quotidien dépend de TMGROUP-40.
- La validation complète depuis Airflow reste à réaliser.
- Les observations sont historiques et issues d'Open-Meteo.
- Le test d'intégration MLflow n'a pas été exécuté.
- La revue de la Pull Request reste nécessaire.
