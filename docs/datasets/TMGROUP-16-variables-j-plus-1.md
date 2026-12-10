# TMGROUP-16 — Variables pour prévoir les besoins en irrigation à J+1

Le jour d’émission `issue_date` et le jour cible `target_date` sont des dates
civiles de la parcelle (Africa/Casablanca pour le snapshot TMGROUP-14).
Le modèle vise le lendemain (`horizon_days = 1`). L’appelant fixe un délai
de disponibilité vérifié auprès de sa source. Le dernier jour météo
autorisé est `weather_cutoff_date = issue_date - availability_delay_days`.
Un délai nul suppose que tous les agrégats de J sont déjà disponibles à
l’émission, après la fin de leur période d’observation.

| Variables | Unité | Source | Dernière date d’observation | Conditions de disponibilité |
|---|---|---|---|---|
| `temperature_mean_c_lag_{0,1,3,7}d` | °C | Température moyenne journalière | J moins le retard | Jour observé et publié avant émission |
| `precipitation_sum_mm_lag_{0,1,3,7}d` | mm | Pluie journalière | J moins le retard | Jour observé et publié avant émission |
| `relative_humidity_mean_pct_lag_{0,1,3,7}d` | % | Humidité moyenne journalière | J moins le retard | Jour observé et publié avant émission |
| `et0_fao_mm_lag_{0,1,3,7}d` | mm | ET0 journalière FAO | J moins le retard | Jour observé et publié avant émission |
| `precipitation_sum_mm_7d_sum` | mm | Somme de la pluie de J−6 à J | J | Sept valeurs journalières disponibles |
| `temperature_mean_c_7d_mean` | °C | Moyenne de la température de J−6 à J | J | Sept valeurs journalières disponibles |
| `relative_humidity_mean_pct_7d_mean` | % | Moyenne de l’humidité de J−6 à J | J | Sept valeurs journalières disponibles |
| `et0_fao_mm_7d_mean` | mm | Moyenne de l’ET0 de J−6 à J | J | Sept valeurs journalières disponibles |
| `day_of_year_sin`, `day_of_year_cos` | Sans unité | Jour de l’année de J+1, période de 365 ou 366 jours | Sans objet | Calculable à J |
| `month`, `season` | Mois entier, saison catégorielle | Calendrier de J+1, saisons météorologiques de l’hémisphère nord | Sans objet | Calculable à J |

Les jours sont indexés par date, donc un jour absent ne décale pas les
retards. Les valeurs manquantes et les fenêtres incomplètes restent nulles
(`None` en Python, cellule vide en CSV). Avec un délai positif, les fenêtres
fixes finissant à J sont incomplètes. Le modèle devra appliquer sa politique
de valeurs manquantes de la même façon à l’entraînement et à l’inférence.

Le snapshot ERA5 versionné sert de démonstration rétrospective. Même pour
J ou les jours précédents, sa présence dans le CSV ne prouve pas sa
disponibilité historique à l’heure de décision. Pour un test opérationnel,
utiliser des observations dont la disponibilité à J est vérifiée et fournir
au transformateur le snapshot effectivement disponible à cet instant.
La version actuelle utilise uniquement des agrégats historiques. Toute
extension avec une prévision de J+1 devra vérifier l’horodatage de son émission.
La culture, le stade et le Kc dépendent du calendrier validé de TMGROUP-18.
La première version fonctionne sans données satellite.

## Exécution

Depuis la racine du dépôt, pour la démonstration rétrospective :

```bash
PYTHONPATH=src python -m irrigation_edge_ai.weather_features \
  datasets/tmg14/weather_2021_2025.csv /tmp/tmg16-features.csv \
  --weather-source tmg14-era5-retrospectif --availability-delay-days 0
PYTHONPATH=src python -m unittest discover -s tests -p test_weather_features.py -v
```

Le fichier de sortie doit être nouveau. En Python, appeler
`build_weather_features(weather_rows, issue_dates, weather_source=..., availability_delay_days=...)`
pour l’entraînement par lot ou avec `[issue_date]` pour une seule prédiction.
Utiliser `FEATURE_COLUMNS` pour choisir les variables du modèle. Les dates,
l’horizon, la borne météo et la provenance sont conservés comme métadonnées.
Pour l’entraînement, joindre la cible sur `target_date` et appliquer les
frontières de TMGROUP-17. Si le proxy d’irrigation est calculé à partir de la
météo de J+1, ces observations restent réservées au calcul de la cible.
