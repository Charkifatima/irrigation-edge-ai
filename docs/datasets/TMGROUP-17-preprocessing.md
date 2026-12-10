# TMGROUP-17 — prétraitement temporel J → J+1

## Objectif

Ce pipeline prépare les données météo quotidiennes pour TMGROUP-19. Chaque exemple
utilise une date d’émission `issue_date = J`, une cible `target_date = J+1` et
un horizon d’un jour. La cible est explicitement le **proxy agronomique**
`net_irrigation_proxy_mm_day`, exprimé en mm/jour. Il ne s’agit pas d’une mesure
d’irrigation de terrain.

## Construction

Les fonctions existantes de TMGROUP-16 fournissent les lags, moyennes mobiles,
variables calendaires et valeurs à la date d’émission. Le délai de publication
est fixé à zéro dans cette version: les agrégats journaliers de J sont supposés
disponibles à l’émission. TMGROUP-18 fournit le bilan hydrique FAO-56 inspiré
pour produire la cible proxy de J+1.

Le bilan est appliqué uniquement à l’intérieur du calendrier culturel tomate
défini par TMGROUP-18. Hors saison, l’adaptateur positionne un besoin proxy à
zéro, car aucun tournesol/tomate n’est recensé dans ce calendrier. Cette règle
est une limite documentaire et ne remplace aucune donnée terrain.

## Splits

| Partition | Période des `issue_date` | Règle |
|---|---|---|
| Train | 2021-01-01 → 2023-12-31 | `target_date` doit rester dans le même intervalle |
| Validation | 2024-01-01 → 2024-12-31 | `target_date` doit rester dans le même intervalle |
| Test | 2025-01-01 → 2025-12-31 | réservé à l’évaluation finale |

Les exemples dont la cible quitte leur partition sont supprimés. Les jeux de
cibles sont disjoints. Le test n’est jamais utilisé pour ajuster le pipeline ni
choisir des hyperparamètres.

## Préprocessing anti-fuite

`SimpleImputer(median)` et `StandardScaler` sont ajustés uniquement sur le train.
Les données de validation et de test utilisent uniquement `transform`. Les
features historiques sont construites avec les dates J et précédentes. La cible
est calculée uniquement à partir de J+1 et n’est jamais ajoutée aux features.
L’ordre chronologique, les dates dupliquées, les trous journaliers, les horizons
et les chevauchements de cibles sont vérifiés.

## Sorties

Dans `data/processed/tmg17/`:

- `X_train.npy`, `y_train.npy`
- `X_validation.npy`, `y_validation.npy`
- `X_test.npy`, `y_test.npy`
- `preprocessing_pipeline.joblib`
- `temporal_splits.npz`
- `variable_schema.json`
- `temporal_bounds.json`
- `partition_counts.json`
- `dataset_metadata.json`

## Relance

```bash
python -m irrigation_edge_ai.temporal_preprocessing \
  --input datasets/tmg14/weather_2021_2025.csv \
  --output data/processed/tmg17
```

Interface Python:

```python
from irrigation_edge_ai.temporal_preprocessing import load_preprocessing

data = load_preprocessing()
X_train = data["X_train"]
y_train = data["y_train"]
X_validation = data["X_validation"]
y_validation = data["y_validation"]
X_test = data["X_test"]
y_test = data["y_test"]
pipeline = data["pipeline"]
feature_names = data["feature_names"]
metadata = data["metadata"]
```
