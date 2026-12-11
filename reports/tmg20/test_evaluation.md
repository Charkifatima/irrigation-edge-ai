# TMGROUP-20 — Évaluation finale sur test 2025

**Cette évaluation porte sur un proxy agronomique, pas sur des mesures terrain.**

- Modèle retenu sur validation: `random_forest`
- Période test: 2025-01-01 à 2025-12-31
- Lignes test: 364
- Cible: `net_irrigation_proxy_mm_day` (agronomic proxy; not measured field irrigation)
- Culture: tomate démonstrative; point ERA5 unique Aït Melloul
- Snapshot SHA-256: `d4e28c80d780eafde90143a30757aebba57604ece2bf8fc0e1bbb7314e1f7120`

| Référence / modèle | MAE (mm/jour) | RMSE (mm/jour) | Biais (mm/jour) | Lignes |
|---|---:|---:|---:|---:|
| random_forest | 0.200008 | 0.469461 | 0.028926 | 364 |
| Persistance J→J+1 | 0.189305 | 0.479064 | 0.000000 | 364 |
| Proxy déterministe (identité) | 0.000000 | 0.000000 | 0.000000 | 364 |

## Erreurs par mois

| Mois | MAE | RMSE | Biais | Lignes |
|---|---:|---:|---:|---:|
| 2025-01 | 0.000000 | 0.000000 | 0.000000 | 31 |
| 2025-02 | 0.000000 | 0.000000 | 0.000000 | 28 |
| 2025-03 | 0.020889 | 0.083554 | 0.020889 | 31 |
| 2025-04 | 0.526110 | 0.901439 | 0.375397 | 30 |
| 2025-05 | 0.279311 | 0.352808 | -0.018244 | 31 |
| 2025-06 | 0.647282 | 0.904647 | -0.027189 | 30 |
| 2025-07 | 0.381338 | 0.513625 | 0.012684 | 31 |
| 2025-08 | 0.498286 | 0.779365 | -0.045774 | 31 |
| 2025-09 | 0.034219 | 0.083845 | 0.034219 | 30 |
| 2025-10 | 0.000000 | 0.000000 | 0.000000 | 31 |
| 2025-11 | 0.000000 | 0.000000 | 0.000000 | 30 |
| 2025-12 | 0.000000 | 0.000000 | 0.000000 | 30 |

## Erreurs par saison

| Saison | MAE | RMSE | Biais | Lignes |
|---|---:|---:|---:|---:|
| automne | 0.011281 | 0.048141 | 0.011281 | 91 |
| hiver | 0.000000 | 0.000000 | 0.000000 | 89 |
| printemps | 0.268957 | 0.554953 | 0.119548 | 92 |
| été | 0.511220 | 0.749483 | -0.016261 | 92 |

## 20 erreurs absolues les plus fortes

| Date cible | Réel | Prédit | Erreur |
|---|---:|---:|---:|
| 2025-08-09 | 8.117200 | 5.598845 | -2.518355 |
| 2025-04-16 | 0.198000 | 2.699293 | 2.501293 |
| 2025-04-15 | 0.000000 | 2.405480 | 2.405480 |
| 2025-04-14 | 0.000000 | 2.125025 | 2.125025 |
| 2025-06-19 | 5.485500 | 7.582168 | 2.096668 |
| 2025-06-28 | 10.453500 | 8.472028 | -1.981472 |
| 2025-04-13 | 0.000000 | 1.940711 | 1.940711 |
| 2025-06-27 | 7.981000 | 6.134584 | -1.846416 |
| 2025-06-18 | 7.026500 | 5.283019 | -1.743481 |
| 2025-08-10 | 8.439850 | 6.844661 | -1.595189 |
| 2025-08-12 | 5.068900 | 6.650328 | 1.581428 |
| 2025-06-30 | 5.497000 | 7.076949 | 1.579949 |
| 2025-07-15 | 7.532500 | 6.015357 | -1.517143 |
| 2025-08-06 | 5.758650 | 4.396784 | -1.361866 |
| 2025-08-08 | 6.401000 | 5.123127 | -1.277873 |
| 2025-06-14 | 6.267500 | 5.049226 | -1.218274 |
| 2025-06-11 | 5.922500 | 4.707693 | -1.214807 |
| 2025-07-04 | 7.153000 | 6.121484 | -1.031516 |
| 2025-07-25 | 4.871300 | 5.889356 | 1.018056 |
| 2025-04-12 | 0.000000 | 0.989515 | 0.989515 |

## Limites

- La cible est un proxy TMGROUP-18, pas une mesure d’irrigation terrain.
- Le jeu représente un seul point météo ERA5 et une saison tomate démonstrative.
- Il n’y a aucune parcelle ou culture réelle indépendante pour mesurer la précision.
- La disponibilité météo est hypothétique avec availability_delay_days=0.
- 2025 est utilisé une seule fois après la sélection figée sur 2024.
- Les jours hors saison peuvent contribuer à une cible proxy égale à zéro.

Les fichiers détaillés sont `test_predictions.csv` et `test_evaluation.json`.
