# TMGROUP-41 — Disponibilité, complétude, backfill et alertes

## Architecture

Le DAG TMGROUP-40 conserve la collecte, les contrôles de qualité et la
production des features J+1. Trois tâches sont ajoutées :

- `wait_for_weather_data` : sensor après collecte et avant chargement.
  Vérifie la présence des fichiers cache et les dates attendues ; attend
  au maximum 60 secondes (5 secondes entre vérifications, mode reschedule).
  Une source indisponible peut aussi échouer explicitement à la collecte,
  notamment en mode offline. Un lot incohérent échoue sans imputation.
- `backfill_weather` : désactivée par défaut. Lorsque les deux paramètres
  `backfill_start_date` et `backfill_end_date` sont fournis, persiste le
  sous-lot validé par TMGROUP-39 dans PostgreSQL métier, puis contrôle
  les identifiants attendus. Les deux dates doivent appartenir à la fenêtre
  source du run (actuellement 8 jours). Le CLI autonome weather_backfill
  reste disponible pour des lots historiques distincts.
- `check_expected_batch` : contrôle le nombre de dates, les lignes validées,
  la ligne de features et le watermark du lot. Si backfill activé, vérifie
  aussi la complétude PostgreSQL du lot demandé. Le bilan JSON expose
  `completion` et `backfill`.

Airflow 2.10.5 conserve SQLAlchemy 1.4 ; le worker PostgreSQL utilise
SQLAlchemy 2 et psycopg 3 dans un environnement virtuel distinct. Il reprend
la fonction `run_backfill` et les contraintes d'unicité existantes.

## Reproduction locale

Préparer les secrets locaux existants selon le guide TMGROUP-40. Ne jamais
mettre de secrets dans Git. Depuis la racine du projet (ajouter sudo si nécessaire) :

```bash
docker compose --profile airflow config --quiet
docker compose --profile airflow build airflow
docker compose --profile airflow --profile data-pipeline up -d --wait airflow-postgres postgres smtp-test
docker compose --profile airflow run --rm --no-deps airflow airflow db migrate
docker compose --profile airflow run --rm --no-deps airflow airflow dags list-import-errors
```

Après migration métier (Alembic) et disponibilité d'un lot historique :

```bash
docker compose --profile airflow --profile data-pipeline run --rm --no-deps airflow \
  airflow dags test irrigation_daily_dataops 2025-11-13T06:00:00+00:00 \
  --conf '{"issue_date":"2024-08-08","offline":false,"backfill_start_date":"2024-08-06","backfill_end_date":"2024-08-08"}'
```

Rejouer le même lot avec `offline:true` et une date logique différente,
puis comparer les rapports et les identifiants PostgreSQL. Le premier run
peut insérer les observations absentes ; le second doit insérer 0 ligne.
Le mode offline exige le cache exact de la collecte initiale.

Pour provoquer un échec contrôlé, choisir une date sans cache :

```bash
docker compose --profile airflow run --rm --no-deps \
  -e TMGROUP41_SMTP_ENABLED=1 airflow \
  airflow dags test irrigation_daily_dataops 2025-11-15T06:00:00+00:00 \
  --conf '{"issue_date":"2024-01-01","offline":true}'
docker compose --profile airflow logs --tail=100 smtp-test
```

Le récepteur SMTP local (Python 3.11 DebuggingServer) ne relaie aucun email
et n'expose aucun port sur l'hôte ; le message reçu est visible dans ses logs.
Le callback conserve le diagnostic JSON même si l'alerte est indisponible.
L'échec final du rapport ne déclenche pas un doublon d'alerte pour le même
échec de tâche. L'envoi est désactivé par défaut. Pour un serveur SMTP externe,
une décision de l'équipe et une configuration d'authentification/TLS dédiée
seront nécessaires ; aucune alerte réelle n'est configurée ici.

## Tests

```bash
docker compose run --rm --no-deps dev python -m unittest discover -s tests -p 'test_airflow_tmg41.py' -v
docker compose --profile airflow run --rm --no-deps airflow python -m unittest discover -s /opt/airflow/tests -p 'test_airflow_dag.py' -v
```

Les résultats des exécutions réelles, les logs de reprise et la preuve SMTP
doivent être ajoutés après validation. Les dates d'exemple sont historiques ;
elles ne prouvent pas la disponibilité des dernières données ERA5 (TMGROUP-50).

## Validation finale du 21/12/2026

| Vérification | Résultat |
|---|---|
| Nouveaux tests unitaires | 9/9 réussis |
| Test de non-régression Airflow | 1/1 réussi |
| Observations météo traitées | 8 |
| Premier backfill | 3 insertions |
| Rejeu | 0 insertion, 3 doublons ignorés |
| PostgreSQL | 68 observations, 68 identifiants uniques |
| Watermark | 2024-08-08 |
| Premier traitement | 1,945 s |
| Rejeu | 1,663 s |
| Échec volontaire | FAILED, conforme |
| Réception SMTP locale | Confirmée |

### Preuve SMTP

Sujet : [IRRIGATION] Echec : wait_for_weather_data

Erreur : Backfill hors du lot source valide pour ce run.

Le message a été reçu par le récepteur SMTP local.
Aucun email externe n'a été envoyé.

### Environnement et limites

- Airflow 2.10.5 et SQLAlchemy 1.4.54.
- Environnement isolé du backfill : SQLAlchemy 2.1.10.
- Construction Airflow à partir des dépendances de l'image dev locale.
- Collecte réelle depuis Ubuntu puis traitement Airflow hors ligne,
  suite à un problème de résolution DNS dans Docker.
- Le délai maximal du sensor est configuré à 60 secondes ;
  les cas de données absentes et incomplètes sont couverts par les
  tests unitaires.
- Le backfill Airflow est limité à la fenêtre source validée.
- La revue par l'équipe reste nécessaire.

Les rapports Airflow et les logs de validation sont conservés localement.
