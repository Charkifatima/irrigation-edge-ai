# TMGROUP-50 — Disponibilité de la météo ERA5

Le DAG quotidien calcule J comme la veille de la fin de l’intervalle
Airflow, en heure de Casablanca. La source historique ERA5 ne garantit
pas une observation complète pour la veille. Le DAG refuse une fenêtre
dont le dernier jour a moins de sept jours d’ancienneté. Sept jours est
une règle de prudence du projet. La couverture réelle et la qualité des
huit jours restent vérifiées avant le calcul des variables.

Le mode automatique conserve la date de référence de l’intervalle
Airflow, même lorsque la tâche est relancée. Un run du 23 décembre demande
donc les observations du 15 au 22 décembre inclus et refuse cette fenêtre
avant collecte. Le mécanisme de rapport existant conserve le motif.
Aucune ligne du 23 décembre n’est fabriquée avec des observations plus
anciennes. TMGROUP-41 couvre le suivi des lots, les alertes et le backfill.

Pour un rejeu rétrospectif, renseigner un `issue_date` explicite
d’au moins sept jours d’âge au moment du lancement. Les coordonnées
par défaut restent celles d’Aït Melloul (30.3342, -9.4972). La date
cible reste J+1. La provenance du CSV indique la source et le modèle.
Le rapport JSON indique également le mode historique, la référence de
disponibilité, l’âge de la dernière observation et le seuil appliqué.
Avec `offline: true`, la fenêtre doit déjà exister dans le cache.

Depuis l’environnement Airflow du projet, exemples de vérification :

```bash
airflow dags test irrigation_daily_dataops 2026-12-23T06:00:00+01:00
airflow dags test irrigation_daily_dataops 2026-12-23T06:00:00+01:00 --conf '{"issue_date":"2025-11-11","offline":true}'
```

Attendu pour le premier run : échec contrôlé avec le diagnostic de
fraîcheur et aucune nouvelle ligne de prévision. Attendu pour le second
run : réussite si le cache du 4 au 11 novembre 2025 est présent, avec
une ligne pour le 12 novembre 2025.
