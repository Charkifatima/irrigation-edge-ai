# Entraînement supervisé v1

## Données, cible et portée

Le run utilise le snapshot local TMGROUP-14
`datasets/tmg14/weather_2021_2025.csv` (1 826 jours, ERA5, point de
démonstration d’Aït Melloul). Le rapport qualité TMGROUP-15 associé indique
1 826 lignes conservées, aucune imputation, aucune exclusion et 100 % de
couverture pour les variables météo requises
([rapport qualité](../../reports/tmg15/quality_report.md)).
Le checkout Windows convertit les fins de ligne en CRLF : le SHA-256 brut du
run diffère donc de celui du rapport, tandis que le SHA après normalisation
LF correspond au checksum TMGROUP-15.

Les variables J→J+1 sont générées par le code TMGROUP-16
([weather_features.py](../../src/irrigation_edge_ai/weather_features.py)) :
retards météo de 0, 1, 3 et 7 jours, agrégats sur 7 jours et variables
calendaires. L’hypothèse de disponibilité est un délai nul : les agrégats du
jour J sont supposés disponibles à l’émission. Les transformations ajustées
sur le train et les partitions temporelles viennent de TMGROUP-17
([temporal_preprocessing.py](../../src/irrigation_edge_ai/temporal_preprocessing.py)).

La cible est `net_irrigation_proxy_mm_day`, produite par le bilan agronomique
déterministe TMGROUP-18, et non une mesure d’irrigation appliquée. Les erreurs
publiées sont exclusivement des erreurs face à ce proxy synthétique. Le proxy
tomate, son calendrier, ses coefficients et ses hypothèses de pluie efficace
sont documentés dans [05_baseline_agronomique.md](05_baseline_agronomique.md).
Hors saison, la cible du preprocessing vaut zéro. Une évaluation incluant ces
jours doit donc être interprétée avec cette limite.

## Protocole temporel v1

- Train : 2021-01-01 à 2023-12-31.
- Validation : 2024, seule partition utilisée pour comparer et choisir les
  candidats.
- Test gelé : 2025, réservé et non utilisé pour l’ajustement, la sélection ou
  le score de ce premier run.
- Les exemples dont la cible J+1 franchit une frontière de partition sont
  exclus. Les nombres de lignes exacts sont enregistrés avec chaque run.
- Seed : `42`.
- Le pipeline médiane/standardisation et l’encodage de la saison sont ajustés
  uniquement sur train par TMGROUP-17.
- Modèles CPU : régression linéaire, Random Forest (100 arbres, profondeur 5,
  feuille minimale 3, 1 worker) et Gradient Boosting (80 estimateurs,
  profondeur 2, taux 0,05).
- Baseline de prévision : persistance J→J+1, soit la cible proxy de J utilisée
  comme prédiction pour J+1.
- Référence : identité du générateur TMGROUP-18 face aux labels proxy. Son
  erreur nulle est déterministe et ne constitue pas une prévision, car elle
  dépend de la météo réalisée du jour cible.

Le modèle retenu minimise la MAE de validation parmi les trois candidats. Le
split n’est pas une validation croisée. Cinq années de météo réanalysée et une
cible calculée ne permettent pas de conclure à une généralisation à une
parcelle ni à une précision terrain.

## Installation et entraînement reproductible

Python 3.11+; scikit-learn, NumPy et SciPy sont déclarés dans les dépendances
du projet. L’extra `ml` fournit joblib pour la sérialisation :

```powershell
python -m pip install -e ".[ml]"
```

Depuis la racine du dépôt, sur PowerShell :

```powershell
python -m irrigation_edge_ai.modeling train --input datasets\tmg14\weather_2021_2025.csv --output-dir models\irrigation_proxy --preprocessing-dir data\processed\tmg17 --seed 42 --area-m2 10000
```

Les hyperparamètres des trois candidats et les versions effectives de Python,
scikit-learn, NumPy, SciPy et joblib sont conservés dans `run_metrics.json`.
L’aire n’est pas une variable du modèle : elle sert seulement à convertir la
hauteur prédite en volume. Comme `1 mm × 1 m² = 1 L`, à 10 000 m², 1 mm/jour
correspond à 10 000 L/jour.

## Sorties locales

Les artefacts générés sont ignorés par Git :

- `models/irrigation_proxy/run_metrics.json` : checksum du snapshot, périodes,
  versions, seed, schéma, métriques, lignes, durées et résultat MLflow.
- `models/irrigation_proxy/selected_model.joblib` : pipeline sérialisé complet,
  incluant le preprocessing TMGROUP-17 et le modèle retenu, avec le schéma
  d’entrées versionné.
- `models/irrigation_proxy/validation_predictions.csv` et
  `validation_report.md` : prédictions des baselines et candidats sur 2024.
- `data/processed/tmg17/` : matrices, schéma et pipeline de preprocessing
  exportés par TMGROUP-17.
- Si MLflow est installé, les runs sont enregistrés dans le tracking configuré
  (`--mlflow-uri` ou `MLFLOW_TRACKING_URI`), sinon les métriques JSON locales
  restent disponibles. L’extra existant s’installe avec
  `python -m pip install -e ".[mlflow]"`.

## Prédiction locale

Après l’entraînement, `--date` désigne le jour cible J+1. Les entrées météo
sont calculées à partir des données disponibles au jour d’émission J; les
valeurs à la date cible et après ne sont pas utilisées :

```powershell
python -m irrigation_edge_ai.modeling predict --input datasets\tmg14\weather_2021_2025.csv --model models\irrigation_proxy\selected_model.joblib --date 2025-06-05 --area-m2 10000
```

Le JSON affiche le jour d’émission, la coupure météo, le proxy prévu en
mm/jour et son volume net en litres pour la surface donnée. Il s’agit d’une
prédiction de proxy, pas d’une recommandation d’irrigation terrain.

## Résultats du run

Run du 2026-12-08, seed 42, snapshot de SHA-256
`d4e28c80d780eafde90143a30757aebba57604ece2bf8fc0e1bbb7314e1f7120`,
Python 3.14.3, scikit-learn 1.10.0, NumPy 2.5.5, SciPy 1.18.1 et joblib
1.6.0. Les 1 826 jours donnent 1 094 exemples train, 365 validation et 364
exemples de test gelé. Toutes les métriques ci-dessous sont des erreurs face
au proxy agronomique uniquement :

L'empreinte historique ci-dessus correspond au même CSV sérialisé avec des
fins de ligne CRLF. Le fichier versionné est en LF et son SHA-256 est
`5d659f935a76dd03627d75345395aa0408e4a1a4c90a60e10241a67ddb3bf7d1`.
Les valeurs du CSV sont identiques; les rapports TMGROUP-20 sont régénérés à
partir du fichier versionné.

| Référence / modèle | Lignes validation | MAE (mm/jour) | RMSE (mm/jour) | Fit + prédiction CPU (s) |
|---|---:|---:|---:|---:|
| Générateur agronomique (identité; météo réalisée) | 365 | 0,000000 | 0,000000 | n/a |
| Persistance J→J+1 | 365 | 0,172174 | 0,393128 | n/a |
| Régression linéaire | 365 | 0,635970 | 0,955291 | 0,024468 |
| Random Forest | 365 | 0,178861 | 0,383115 | 0,554138 |
| Gradient Boosting | 365 | 0,319607 | 0,513294 | 0,307297 |

Le Random Forest est retenu par MAE minimale parmi les candidats ML, mais sa
MAE est légèrement supérieure à celle de la persistance; son RMSE est
légèrement inférieur. Le preprocessing a duré 0,781725 s sur cette machine.
Les jours hors saison, dont la cible proxy vaut zéro, sont inclus; les scores
ne sont donc pas des performances terrain et ne permettent pas de conclure à
une généralisation. Le test 2025 est resté gelé et n’a pas été scoré. MLflow
n’était pas installé; les paramètres, métriques et prédictions ont été
enregistrés localement.

La commande de prédiction locale a été exécutée pour le 2025-06-05 à partir de
la météo coupée au 2025-06-04 : 5,653947 mm/jour, soit 56 539,47 L/jour pour
10 000 m² (`1 mm × 10 000 m² = 10 000 L`). Cette valeur est une prédiction du
proxy, pas une recommandation d’irrigation mesurée.
