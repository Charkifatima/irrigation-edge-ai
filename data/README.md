# Données

- `raw/` : données sources locales, non versionnées. Le sous-dossier
  `open_meteo/` contient les réponses brutes Open-Meteo, les CSV journaliers
  et leurs métadonnées/checksums.
- `processed/` : données préparées locales, non versionnées.
- Les données météo sont des réanalyses ERA5 sur grille (~0,25°, 25 km),
  sous licence CC BY 4.0 via Open-Meteo ; elles ne sont pas des observations
  locales de parcelle. Voir la section « Collecte météo historique Open-Meteo »
  du README pour le schéma, les unités, l’attribution et les conditions d’usage.
- Ne pas déposer de données personnelles ou de secrets. Les petits jeux de test synthétiques pourront être versionnés dans `tests/fixtures/`.

Aucun jeu de données n’est livré par TMGROUP-9.
