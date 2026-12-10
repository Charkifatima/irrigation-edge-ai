# 05 – Baseline agronomique et protocole d’évaluation

## Portée et statut de la cible

Aucune mesure de terrain des volumes ou besoins d’irrigation n’est disponible
dans les données météo du projet. La cible calculée ici est donc un
**proxy agronomique**, pas une observation ni une vérité terrain. La MAE et la
RMSE rapportées ci-dessous mesurent uniquement l’erreur d’une prévision face à
ce proxy; elles ne mesurent pas la précision agronomique ou opérationnelle sur
une parcelle.

Le proxy est reproductible à partir d’un CSV météo journalier contenant
`date`, `et0_fao_mm` et `precipitation_sum_mm`. Le code vérifie les valeurs
manquantes, les dates dupliquées et la présence de chaque jour des saisons
calculées.

## Hypothèses agronomiques explicites

| Paramètre | Valeur de démonstration | Source / statut |
|---|---:|---|
| Culture | Tomate | Exemple, culture réelle de la parcelle non identifiée |
| Calendrier | Plantation le 1er avril; 30 j initial, 40 j développement, 45 j mi-saison, 30 j fin; 145 j au total | FAO-56, tableau 11: exemple tomate méditerranéen avril/mai; date fixe au 1er avril choisie pour rendre le calcul reproductible, à valider localement |
| Kc | Initial 0,60; mi-saison 1,15; fin 0,70 | Valeurs tabulées FAO-56, tableau 12; Kc interpolé linéairement en développement et en fin de cycle |
| Sol illustratif | Loamy sand; θFC = 0,15, θWP = 0,06 m³/m³ | Paramètres de l’exemple FAO-56 no 36; pas une analyse du sol de la parcelle |
| Profondeur racinaire Zr | 0,8 m | Exemple tomate FAO-56 no 36; valeur dans la plage tomate du tableau 22 |
| Fraction p | 0,40 | FAO-56, tableau 22, tomate |
| Stock initial | Déficit Dr = 0 mm au 1er avril (sol à la capacité au champ) | Hypothèse de simulation, non mesurée |
| Ruissellement et remontée capillaire | Ignorés | Simplification du proxy; l’excédent de pluie après remplissage du déficit est compté comme drainage |
| Efficacité d’irrigation | Non appliquée | La cible et les litres sont nets; le besoin brut exige une efficacité connue |

Le stockage disponible est calculé ainsi:

```text
TAW = 1000 × (θFC − θWP) × Zr = 1000 × (0,15 − 0,06) × 0,8 = 72 mm
RAW = p × TAW = 0,40 × 72 = 28,8 mm
```

Le déficit est remis à `RAW` après chaque apport proxy. Cette hypothèse est un
ordonnancement théorique journalier; elle ne représente pas les pratiques
d’irrigation réellement observées.

## Formule journalière

Les profondeurs d’eau sont en **mm/jour**:

```text
ETc = Kc × ET0
Pluie efficace = min(pluie, Dr_précédent + ETc)
Dr_sans_irrigation = max(0, Dr_précédent + ETc − pluie efficace)
I_proxy = max(0, Dr_sans_irrigation − RAW)
Dr_suivant = Dr_sans_irrigation − I_proxy
```

Cette règle suppose que la pluie s’infiltre d’abord pour compenser le déficit
et l’ETc journalière; le surplus est compté comme drainage. Elle ne modélise ni
ruissellement, ni intensité de pluie, ni remontée capillaire, ni stress
hydrique. C’est une simplification explicite du bilan de la zone racinaire de
FAO-56, pas une formule locale validée.

## Exemple chiffré et unités

Le 1er mai 2021 du jeu TMGROUP-14:

- ET0 = 4,73 mm/jour; Kc = 0,61375 (premier jour de développement);
- ETc = 4,73 × 0,61375 = 2,9030375 mm/jour;
- pluie = 0 mm; Dr précédent = RAW = 28,8 mm;
- I_proxy = 28,8 + 2,9030375 − 28,8 = 2,9030375 mm;
- pour 10 000 m² (1 ha), volume net = 2,9030375 × 10 000 =
  **29 030,375 litres**.

La conversion utilisée est `1 mm × 1 m² = 1 litre`. La surface est requise:
une profondeur en mm seule ne donne pas un volume. La sortie CSV conserve
ET0, Kc, ETc, pluie efficace, déficit, TAW, RAW, proxy en mm et volume en
litres pour permettre de vérifier chaque étape.

## Données et évaluation publiées

Le résultat de référence ci-dessous est calculé sur
[`weather_2021_2025.csv`](../../datasets/tmg14/weather_2021_2025.csv), décrit
dans [TMGROUP-14](../datasets/TMGROUP-14-historique.md). Ce snapshot contient
1 826 jours de réanalyse ERA5 Open-Meteo pour le point de démonstration
d’Aït Melloul (30,3342; -9,4972), et non des mesures de parcelle. Il ne
correspond **pas** aux coordonnées de Casablanca (33,5731; -7,5898) fournies
pour le contexte de collecte. Les scores doivent être recalculés avec le
fichier météo de Casablanca avant d’être utilisés pour ce lieu.

Sur les cinq saisons complètes 2021–2025:

| Référence / prévision | Jours évalués | MAE (mm/jour) | RMSE (mm/jour) |
|---|---:|---:|---:|
| Générateur déterministe du proxy comparé à lui-même | 725 | 0 | 0 |
| Persistance: prévision du jour = proxy du jour précédent | 720 | 0,483638 | 0,758148 |

Le score nul du générateur est une vérification d’identité, **pas** une
performance prédictive. La persistance est évaluée sur les jours suivants au
sein de chaque saison; le premier jour de chaque saison est exclu faute de
valeur précédente. Toutes les métriques sont face au proxy uniquement et
aucune ne doit être décrite comme une erreur face à une vérité terrain. Cette
mesure descriptive couvre toutes les saisons disponibles, sans jeu de test
temporel réservé; les futures comparaisons de modèles devront utiliser une
période de test chronologique commune.

## Reproduction

Depuis la racine du dépôt, avec Python 3.11+:

```bash
PYTHONPATH=src python -m irrigation_edge_ai.agronomic_baseline \
  --input datasets/tmg14/weather_2021_2025.csv \
  --output data/processed/tomato_irrigation_proxy.csv \
  --metrics-output data/processed/tomato_proxy_metrics.json \
  --area-m2 10000
```

Les sorties sont locales et ignorées par Git. Pour Casablanca, fournir au
paramètre `--input` le CSV journalier généré par
`irrigation_edge_ai.weather_collect` avec les coordonnées demandées; les
mêmes hypothèses de culture et de sol restent à faire valider localement.

## Références

- Allen, R. G. et al. (1998), FAO Irrigation and Drainage Paper 56,
  [chapitre 6, tableaux 11–12: Kc et durées des stades](https://www.fao.org/4/X0490E/x0490e0b.htm).
- FAO-56,
  [chapitre 8, équations 82–83 et tableaux 19/22: TAW, RAW, sol et racines](https://www.fao.org/4/X0490E/x0490e0e.htm).
- [Sources et provenance météo du projet](01_data_sources.md).
