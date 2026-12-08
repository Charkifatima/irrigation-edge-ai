# TMGROUP-14 — Dataset météo historique

## 1. Objectif

Constituer un historique météorologique pour préparer
l'entraînement du modèle de prévision des besoins en irrigation.

Responsable Jira : Fatima-Ezzahra Baddag.

## 2. Provenance

- Source : Open-Meteo Historical Weather API
- Modèle : ERA5
- Région : Souss-Massa, Maroc
- Point pilote : Aït Melloul (point géographique de démonstration)
- Coordonnées demandées : 30.3342, -9.4972
- Coordonnées de grille retournées : 30.25, -9.50
- Résolution spatiale : environ 25 km
- Résolution temporelle : journalière
- Période : 2021-01-01 au 2025-12-31
- Nombre d'observations : 1826

Les données correspondent à une réanalyse météorologique,
et non à des mesures réalisées sur une parcelle agricole.

## 3. Dictionnaire des données

| Colonne | Description | Unité |
|---|---|---|
| date | Date de l'observation | AAAA-MM-JJ |
| temperature_mean_c | Température moyenne | °C |
| temperature_max_c | Température maximale | °C |
| temperature_min_c | Température minimale | °C |
| precipitation_sum_mm | Précipitations journalières | mm |
| wind_speed_max_kmh | Vitesse maximale du vent | km/h |
| shortwave_radiation_sum_mj_m2 | Rayonnement solaire journalier | MJ/m² |
| et0_fao_mm | Évapotranspiration de référence FAO | mm/jour |
| relative_humidity_mean_pct | Humidité relative moyenne | % |
| relative_humidity_hours_missing | Heures sans mesure d'humidité | heures |
| missing_variables | Noms des variables manquantes | texte |

## 4. Contrôles qualité

- Observations : 1826
- Dates manquantes : 0
- Dates dupliquées : 0
- Valeurs météorologiques manquantes : 0
- Colonne missing_variables vide : comportement attendu

SHA-256 du CSV :

5d659f935a76dd03627d75345395aa0408e4a1a4c90a60e10241a67ddb3bf7d1

## 5. Dataset versionné

Le snapshot CSV est disponible dans :

`datasets/tmg14/weather_2021_2025.csv`

Ce fichier est versionné avec Git et peut être utilisé directement
par les scripts ML après récupération du dépôt.

Il contient des variables météorologiques historiques,
mais aucune cible réelle de besoins en irrigation.

## 6. Reproduction

Depuis la racine du dépôt :

PYTHONPATH=src python3 -m irrigation_edge_ai.weather_collect \
  --latitude 30.3342 \
  --longitude -9.4972 \
  --start-date 2021-01-01 \
  --end-date 2025-12-31

Le collecteur génère :
- weather.csv
- response.json
- metadata.json

Les fichiers bruts sont conservés localement dans data/raw/open_meteo/.

## 7. Limites

- Aucune parcelle agricole réelle n'est identifiée.
- La culture pilote reste à valider.
- Aucune mesure réelle des besoins en irrigation n'est disponible.
- Le dataset météo ne contient pas de label d'irrigation.
- La construction éventuelle d'une cible proxy doit être documentée
  et validée avant l'interprétation des performances du modèle.

## 8. Documentation officielle

https://open-meteo.com/en/docs/historical-weather-api
