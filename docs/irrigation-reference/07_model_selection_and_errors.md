# TMGROUP-20 — Sélection du modèle et analyse d’erreurs

## Règle de sélection

TMGROUP-19 sélectionne, parmi les candidats de machine learning (régression
linéaire, Random Forest et Gradient Boosting), celui ayant la plus petite MAE
en mm/jour sur la validation 2024. La persistance est une référence distincte,
pas un candidat de sélection. La règle est gelée avant toute lecture du test
2025. Le test 2025 est réservé à une unique évaluation finale du modèle, sans
réajustement et sans comparaison utilisée pour modifier le gagnant.

Random Forest a été retenu parce qu'il obtient la plus faible MAE parmi les
candidats ML (0,178861 mm/jour). La persistance a toutefois une MAE plus basse
sur la validation 2024 (0,172174 contre 0,178861) et sur le test 2025
(0,189305 contre 0,200008). Random Forest obtient un RMSE légèrement meilleur
sur ces deux périodes : 0,383115 contre 0,393128 en validation et 0,469461
contre 0,479064 au test. Les résultats du test sont descriptifs et n'ont pas
servi à choisir le modèle.

Les candidats sont comparés à deux références :

- la persistance J→J+1, qui prédit avec la cible proxy du jour d’émission ;
- l’identité déterministe du générateur agronomique TMGROUP-18, avec une erreur
  nulle face à son propre label. Cette identité n’est pas une prévision.

## Exécution reproductible

Depuis la racine du dépôt :

```powershell
python -m pip install -e ".[ml]"
python -m irrigation_edge_ai.modeling train --input datasets\tmg14\weather_2021_2025.csv --output-dir models\irrigation_proxy --preprocessing-dir data\processed\tmg17 --seed 42 --area-m2 10000
python -m irrigation_edge_ai.model_evaluation evaluate --input datasets\tmg14\weather_2021_2025.csv --model models\irrigation_proxy\selected_model.joblib --run-metrics models\irrigation_proxy\run_metrics.json --output-dir reports\tmg20 --preprocessing-dir data\processed\tmg17
```

Le sous-module accepte aussi les valeurs par défaut, donc l’évaluation peut
être lancée simplement avec :

```powershell
python -m irrigation_edge_ai.model_evaluation
```

## Artefacts attendus

- `run_metrics.json` : sélection 2024 et métadonnées du modèle.
- `selected_model.joblib` : pipeline complet TMGROUP-17 + modèle retenu.
- `reports/tmg20/test_evaluation.json` : machine-readable, avec métriques test,
  lignes, groupes mensuels/saisonniers et 20 erreurs absolues les plus fortes.
- `reports/tmg20/test_predictions.csv` : une ligne J+1 par exemple test.
- `reports/tmg20/test_evaluation.md` : tableau lisible et synthèse des limites.

Les scripts doivent produire MAE, RMSE et biais en mm/jour. Les erreurs sont
calculées avec le modèle prédictif moins la cible proxy réelle.

## Portée scientifique

La cible est `net_irrigation_proxy_mm_day`, produite par le bilan TMGROUP-18
pour une tomate démonstrative. Le jeu contient un seul point de réanalyse ERA5
sur 2021–2025, pas plusieurs parcelles ni plusieurs cultures validées.

Le score ne démontre donc ni une précision terrain, ni une généralisation à
une parcelle ou une région. Une référence indépendante, telle que la pluie ou
l’irrigation réellement appliquée, mesurée sur parcelle, est nécessaire pour
revendiquer une précision terrain.

Les limites connues sont :

- ERA5 est une réanalyse sur grille, pas une observation locale.
- `availability_delay_days=0` suppose que les données du jour J sont disponibles
  à l’émission.
- les hypothèses FAO-56, le Kc tomate et la règle de pluie efficace restent des
  hypothèses proxy faute de validation locale ;
- les périodes hors saison, où le proxy peut valoir zéro, peuvent dominer ou
  déformer les métriques ;
- la validation ne comporte que trois années d’entraînement et une année de
  validation ;
- un test de 2025 ne peut pas être utilisé pour affiner une métrique.

## Résultats à publier

Le tableau final doit contenir les lignes, la MAE, la RMSE et le biais du
modèle retenu, de la persistance et du proxy déterministe. Les résultats
défavorables doivent être conservés. Les principales erreurs doivent être
analysées par mois, saison, pluie lag 0 jour et ET0 lag 0 jour, avec les
effectifs de chaque groupe.

## Résultat du premier run gelé

Après sélection sur 2024, le modèle retenu est `random_forest`. Sur 364
exemples du test 2025 :

| Référence / modèle | MAE (mm/jour) | RMSE (mm/jour) | Biais (mm/jour) |
|---|---:|---:|---:|
| Random Forest | 0,200008 | 0,469461 | 0,028926 |
| Persistance J→J+1 | 0,189305 | 0,479064 | 0,000000 |
| Proxy déterministe (identité) | 0,000000 | 0,000000 | 0,000000 |

La persistance est défavorable au Random Forest sur MAE mais le modèle obtient
un RMSE légèrement meilleur. Ce résultat négatif pour la MAE doit être conservé.
Le biais positif signifie que le Random Forest surestime légèrement la cible
proxy sur l’ensemble du test.

Les mois printanier et estivale concentrent les erreurs : juin atteint une MAE
de 0,647282 mm/jour et mai-août présentent les MAE les plus élevées hors
périodes hors saison. Les saisons hiver et automne sont largement nulles ou
très faibles dans cette cible proxy. Les plus fortes erreurs dépassent 2
mm/jour autour du 9 août, du 16 avril et du 19 juin.

Les rapports complets sont conservés sous
`reports/tmg20/test_evaluation.md`,
`reports/tmg20/test_evaluation.json` et
`reports/tmg20/test_predictions.csv`. Ils ne constituent pas une preuve de
précision terrain.
