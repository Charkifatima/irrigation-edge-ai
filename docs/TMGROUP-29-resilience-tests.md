# TMGROUP-29 — Tests de résilience

Responsable : Khadija Chaouki
Date de validation : 09/12/2026

## 1. Objectif

Vérifier la robustesse du pipeline météo face aux erreurs API,
aux données invalides, aux pannes réseau et aux problèmes de cache.

## 2. Résultats des tests

| Scénario | Résultat attendu | Résultat observé |
|---|---|---|
| HTTP 429 temporaire | Nouvelle tentative | Conforme |
| HTTP 429 persistant | Arrêt après 3 tentatives | Conforme |
| HTTP 503 temporaire | Reprise | Conforme |
| HTTP 500 persistant | Échec contrôlé | Conforme |
| Timeout API | Tentatives limitées | Conforme |
| Panne réseau | Reprise après erreur | Conforme |
| Panne réseau persistante | Erreur contrôlée | Conforme |
| Reprise depuis cache | Lecture hors ligne | Conforme |
| Cache absent | Erreur explicite | Conforme |
| Cache corrompu | Rejet par checksum | Conforme |
| Métadonnées incohérentes | Rejet | Conforme |
| Données incomplètes | Détection | Conforme |
| Humidité hors plage | Rejet | Conforme |
| Précipitations négatives | Rejet | Conforme |
| Cache ancien | Statut stale | Conforme |
| Métadonnées invalides | Statut invalid | Conforme |
| Date future | Statut invalid | Conforme |

Les erreurs API et réseau sont simulées dans les tests unitaires.

## 3. Fraîcheur du cache

Module : irrigation_edge_ai.cache_quality

Le seuil proposé est de 48 heures, configurable dans la fonction.
Il concerne la date du téléchargement et non celle des observations.

Statuts :
- fresh : téléchargement récent.
- stale : téléchargement ancien.
- invalid : métadonnées absentes ou invalides.

Résultats observés le 09/12/2026 :
- Aït Melloul : 2,977 heures, fresh.
- Casablanca : 22,651 heures, fresh.

Les caches historiques restent utilisables pour l'entraînement.
Le seuil opérationnel reste à valider avec l'équipe.

## 4. Résilience Kafka et PostgreSQL

Tests réalisés dans TMGROUP-39 :
- 60 observations uniques persistées.
- Rejeu sans doublons.
- Routage des anomalies.
- Reprise après arrêt brutal du consommateur.
- Persistance Kafka après recréation du conteneur.

Voir docs/TMGROUP-39-streaming-etl.md.

## 5. Reproduction

    sudo docker compose --profile data-pipeline run --rm dev python -m unittest discover -s tests -v

Résultats avant intégration du contrôle dans la CLI :
- 62 tests exécutés.
- 61 réussis.
- 0 échec.
- 1 ignoré : intégration MLflow.
- Durée : 1,398 seconde.

## 6. Vérifications restantes

- Mesure CPU, RAM et latence du modèle edge.
- Inférence locale hors ligne.
- Comportement en absence du modèle.
- Intégration des indicateurs de fraîcheur dans le dashboard.
- Validation de la fraîcheur des observations pour la prévision J+1.
- Revue de la Pull Request.

Ces vérifications nécessitent les composants correspondants
de l'équipe.
