# TMGROUP-51 — Monitoring de la dérive des données météo

## Architecture

Le monitoring calcule le Population Stability Index (PSI) sur les entrées
météorologiques numériques du modèle J+1, par fenêtre temporelle. Le résultat
sert à repérer des changements de distribution susceptibles de nécessiter
une investigation.

- `src/irrigation_edge_ai/data_drift.py` calcule le PSI indépendamment des
  sources et de l'interface graphique.
- `src/irrigation_edge_ai/drift_monitoring.py` vérifie les métadonnées du modèle,
  reconstruit la référence, charge la fenêtre de comparaison et produit le
  rapport, également accessible en ligne de commande.
- `dashboard/app.py` présente les résultats dans Model Monitoring, en complément
  des informations de validation, de MLflow et de l'API Edge.

Le calcul se fait en mémoire sur des observations journalières. Il réutilise
les dépendances du projet, le générateur `build_weather_features` (TMGROUP-16)
et le schéma de TMGROUP-17. Le dashboard et le pipeline Jenkins existants
restent les points d'intégration. Aucun service supplémentaire n'est nécessaire.

## Référence d'entraînement

La référence part du snapshot météo associé à `run_metrics.json`. L'empreinte
SHA-256 du CSV doit correspondre à celle enregistrée lors de l'entraînement.
Les bornes de `splits.bounds.train` et le nombre d'exemples enregistrés servent
à reproduire la partition. Chaque exemple contient une date d'émission J et
une date cible J+1 qui doivent toutes les deux appartenir au train.

Le modèle local examiné dans le dépôt a été entraîné sur le snapshot
`datasets/tmg14/weather_2021_2025.csv`, dont la provenance est décrite dans le
[guide TMGROUP-14](../datasets/TMGROUP-14-historique.md). Ce fichier contient
1 826 observations ERA5 d'Aït Melloul de 2021 à 2025. Les bornes enregistrées
sont du 1er janvier 2021 au 31 décembre 2023. Les dates J réellement incluses
s'étendent du 1er janvier 2021 au 30 décembre 2023 (1 094 exemples), avec
des cibles du 2 janvier 2021 au 31 décembre 2023. Les 365 exemples de
validation et les 364 exemples du test réservé sont exclus de la référence.

La référence suit les valeurs des features calculées avant imputation et
standardisation par le pipeline du modèle. Les 20 features météorologiques
surveillées comprennent les valeurs à J, J−1, J−3, J−7 et une agrégation sur
sept jours, avec les mêmes unités que le schéma du modèle.

| Variable journalière | Unité des retards | Agrégation J−6 à J |
|---|---|---|
| Température moyenne | °C | Moyenne (°C) |
| Humidité relative moyenne | % | Moyenne (%) |
| Précipitations | mm/jour | Somme (mm/7 jours) |
| ET0 FAO | mm/jour | Moyenne (mm/jour) |

Les quatre entrées calendaires servent au modèle pour représenter le cycle
saisonnier. Le monitoring cible les distributions météorologiques. Les
premiers jours de train ont des retards et agrégations non calculables,
fidèlement au générateur de features utilisé pendant l'entraînement.

## Sources de comparaison

- **Historique rejoué** — source initialement sélectionnée dans le dashboard.
  Le CSV vérifié est utilisé dans la partie située après les bornes de train.
  Par défaut, les 30 derniers jours complets disponibles sont comparés. La
  date de fin peut être fixée pour reproduire une analyse.
- **PostgreSQL** — la table `weather_measurements`, avec les métadonnées
  de provenance des observations quotidiennes. La fenêtre récente est
  calculée en jours calendaires jusqu'à la veille (fuseau Africa/Casablanca)
  par défaut, avec une date de fin configurable. Le
  flux existant `cache_replay` correspond à une réanalyse historique et
  apparaît comme telle dans les résultats.

La compatibilité des variables, des unités, de la source météo et du point
géographique doit être établie. Pour la référence TMGROUP-14, les coordonnées
demandées sont 30.3342, −9.4972 et le point de grille retourné est 30.25, −9.50.
Les mesures du simulateur de capteurs ne sont jamais utilisées. Les retards
de comparaison sont assemblés après les bornes du train, avec une marge de
sept jours lorsque les observations antérieures sont disponibles. Le service
refuse les chevauchements, les dates futures, les dates dupliquées et les
sources incompatibles. Les lacunes sont indiquées dans le rapport. Les
périodes affichées sont communes aux features, dont les effectifs valides
et manquants varient avec les retards. Le choix PostgreSQL est explicite
et ses erreurs sont renvoyées dans le rapport.

## Calcul et interprétation

Le PSI mesure la divergence entre les proportions observées dans des
intervalles définis par la référence. Il s'exprime ainsi pour `k` classes,
avec `pᵢ` la fréquence relative de référence et `qᵢ` celle de comparaison.

```text
PSI = Σᵢ (qᵢ − pᵢ) × ln(qᵢ / pᵢ)
```

Un score proche de zéro indique des proportions proches. Le PSI permet une
lecture par variable et une représentation graphique des distributions,
avec un calcul léger et déterministe. Dix intervalles de quantiles sont
calculés par défaut à partir des seules valeurs finies de la référence. Les
bornes identiques sont fusionnées et deux classes supplémentaires recueillent
les valeurs strictement inférieures au minimum ou supérieures au maximum.
Si les premiers quantiles coïncident, la valeur minimale forme une classe
distincte, notamment pour les jours sans pluie. Une référence constante se
réduit à trois classes (inférieure, égale, supérieure à la constante).

Pour éviter `ln(0)`, les deux vecteurs de fréquences sont lissés avec
`ε = 0,0001`. Pour `k` classes, on utilise `pᵢ' = (pᵢ + ε)/(1 + kε)` et
`qᵢ' = (qᵢ + ε)/(1 + kε)` dans la formule. Des proportions identiques
conservent un PSI nul. Le graphique montre les fréquences empiriques avant
lissage. Les valeurs manquantes et non finies sont comptées, puis exclues
du calcul statistique. Au moins 20 valeurs finies par feature et par période
sont requises par défaut.

Le monitoring utilise les seuils heuristiques suivants, configurables dans le
calcul.

| Score PSI | Statut |
|---|---|
| < 0,10 | STABLE |
| ≥ 0,10 et < 0,25 | WARNING |
| ≥ 0,25 | DRIFT |
| Calcul impossible ou données insuffisantes | UNAVAILABLE |

Ces seuils sont des choix opérationnels de départ. Leur calibrage nécessite
des historiques par saison, plusieurs fenêtres et une validation des alertes
avec les utilisateurs du modèle. Le statut global suit l'ordre de priorité
DRIFT, WARNING, UNAVAILABLE, STABLE. STABLE exige ainsi un score stable pour
toutes les variables surveillées. Une alerte peut coexister avec des variables
indisponibles, signalées individuellement.

## Reproduction et validation

Depuis la racine du dépôt, avec les dépendances du dashboard installées et
les métadonnées d'un entraînement disponibles localement :

```bash
python -m pip install -e ".[dashboard]"
python -m irrigation_edge_ai.drift_monitoring \
  --dataset datasets/tmg14/weather_2021_2025.csv \
  --metadata models/irrigation_proxy/run_metrics.json \
  --source historical --window-days 30 --end-date 2025-12-31 \
  --output /tmp/tmgroup-51-drift.json
```

Si les artefacts de l'entraînement sont absents après un clone, la commande
documentée `python -m irrigation_edge_ai.modeling train` permet de les
générer dans l'environnement utilisé pour les exploiter.

Pour PostgreSQL, fournir les variables de connexion existantes du projet
(`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`,
`POSTGRES_PORT`), sans les commiter. Sélectionner `--source postgres`.
Depuis l'hôte avec le port PostgreSQL publié de la configuration locale :

```bash
POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=5433 \
  python -m irrigation_edge_ai.drift_monitoring --source postgres --window-days 30
```

Adapter le port à `POSTGRES_HOST_PORT` si nécessaire. Le dashboard Compose
utilise directement les variables de connexion du service PostgreSQL.
La CLI fournit également les paramètres `--warning-threshold`,
`--drift-threshold`, `--min-observations` et `--bins`. Elle produit un rapport
JSON sur la sortie standard, et écrit le même rapport dans `--output` si
fourni. Le code de sortie 1 signale un statut global UNAVAILABLE.
Le mode historique fonctionne hors ligne à partir du CSV et des métadonnées,
y compris en l'absence de MLflow et de PostgreSQL.

```bash
PYTHONPATH=. streamlit run dashboard/app.py
ruff check src tests dashboard
python -m pytest -q tests
```

Dans le dashboard, ouvrir Model Monitoring et choisir la source, la taille
de la fenêtre et sa date de fin. Une alerte indique les écarts calculés, avec
le contexte du modèle et des observations utilisées. Une référence absente
ou une comparaison impossible donne un statut indisponible avec une raison.

## Résultats réels du 22 décembre 2026

Le calcul a été exécuté sur les métadonnées de l'entraînement local du modèle
`random_forest`, version `local-5d659f935a76-42`. Le CSV de référence possède
l'empreinte SHA-256 suivante.

```text
5d659f935a76dd03627d75345395aa0408e4a1a4c90a60e10241a67ddb3bf7d1
```

La fenêtre historique rejouée du **2 au 31 décembre 2025** contient 30 jours
observés et aucun jour manquant. La référence contient 1 094 exemples
d'entraînement, avec 1 094 valeurs finies à J, 1 093 à J−1, 1 091 à J−3,
1 087 à J−7 et 1 088 pour les agrégations sur sept jours, pour chacune des
quatre familles de variables. La comparaison contient 30 valeurs finies pour
chacune des 20 features. Les dates J reconstruites de la référence ont aussi
été confrontées au fichier local `temporal_splits.npz` et concordent exactement.

**Statut global DRIFT** (19 DRIFT, 1 WARNING). Les PSI arrondis à quatre
décimales sont les suivants.

| Famille | J | J−1 | J−3 | J−7 | Agrégation 7 j |
|---|---:|---:|---:|---:|---:|
| Température moyenne | 6,2807 | 6,1337 | 5,9149 | 5,7524 | 6,8275 |
| Précipitations | 0,4044 | 0,4040 | 0,4033 | 0,1058 (WARNING) | 1,4929 |
| Humidité relative | 1,0640 | 0,9568 | 0,8703 | 0,8054 | 1,1496 |
| ET0 FAO | 6,3458 | 6,2690 | 6,2154 | 5,9330 | 7,3162 |

La fenêtre récente PostgreSQL (22 novembre au 21 décembre 2026) donne
UNAVAILABLE avec zéro observation compatible. Une requête en lecture seule
a confirmé 20 observations rejouées d'Aït Melloul du 1er au 20 janvier 2021
(exclues pour chevauchement avec le train) et 17 observations de Casablanca du
1er au 17 novembre 2025 (point différent de la référence). Le CLI donne aussi
UNAVAILABLE pour la fenêtre historique PostgreSQL se terminant le 17 novembre
2025. Aucun score ne peut être calculé à partir de ces fenêtres pour la
référence du modèle examiné.

Les deux exécutions de la CLI historique avec la même date de fin et les
mêmes paramètres ont produit des rapports JSON identiques octet par octet.
Un test Streamlit avec les métadonnées et l'artefact locaux a affiché les
20 scores, le graphique de distribution et le statut DRIFT sans exception.
Avec une fenêtre de cinq jours, l'interface a affiché « Non disponible ».
Les métriques de validation existantes (MAE 0,1789 et RMSE 0,3831 mm/jour)
étaient également visibles, lues depuis les métadonnées enregistrées.

### Vérifications exécutées

| Commande ou vérification | Résultat |
|---|---|
| `ruff check src tests dashboard` | Réussi |
| `python -m pytest -q tests` | 145 réussis, 4 ignorés, 2 avertissements de dépendances |
| `python -m unittest discover -s tests -v` | 145 exécutés dont 4 ignorés, OK |
| `docker compose --profile dashboard config -q` | Réussi |
| Démarrage local Streamlit | HTTP 200 sur `/_stcore/health` |
| CLI PostgreSQL locale, lecture seule | UNAVAILABLE (aucune observation compatible) |

Les quatre tests ignorés sont les intégrations optionnelles Airflow et
MLflow Tracking/Registry. Les tests de la nouvelle fonctionnalité couvrent
27 cas unitaires et d'intégration, y compris les données manquantes, la
cohérence des seuils, les dates et le rejeu. La validation locale a utilisé
Python 3.14.4. Le projet cible Python ≥ 3.11. Une reconstruction de l'image
Docker et une exécution sur un agent Jenkins distant restent à effectuer.

## Limites

Une fenêtre hivernale de 30 jours comparée à trois années couvrant toutes les
saisons peut naturellement présenter une dérive élevée. Les lags et fenêtres
glissantes sont corrélés et le PSI ne constitue pas un test d'hypothèse avec
une probabilité d'erreur statistique contrôlée. Il résume les distributions
marginales et peut être sensible à la taille de l'échantillon et aux classes.

La référence est une réanalyse ERA5 en un point de grille. La cible du modèle
est un proxy agronomique. Une dérive des entrées ne permet pas de conclure à
une baisse de performance ou à une nécessité de réentraînement. L'évaluation
de nouvelles MAE/RMSE nécessite des cibles observées et un protocole temporel
d'évaluation adapté. Les métriques de validation historiques restent
disponibles dans le dashboard.
