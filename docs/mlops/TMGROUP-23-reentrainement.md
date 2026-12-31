# TMGROUP-23 — Réentraînement, versions et retour arrière

Une version est traçable par le SHA-256 du CSV d’entrée, le commit Git, le
seed, l’algorithme, le run d’entraînement MLflow, le nom et le numéro de
version Registry. Conserver le snapshot, le rapport de métriques et le
schéma du pipeline avec la preuve de validation. Un changement de données
donne un nouveau SHA-256. Deux réentraînements sur le même snapshot
partagent ce SHA-256 et ont des identifiants de run distincts.

## Réentraîner une version

Depuis la racine d’un clone Git propre, choisir un nouveau dossier de
sortie. Sous PowerShell, avec le profil MLflow du projet démarré :

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -e ".[registry,edge]" pytest
$env:MLFLOW_TRACKING_URI = "http://127.0.0.1:5001"
git rev-parse HEAD
Get-FileHash datasets/tmg14/weather_2021_2025.csv -Algorithm SHA256
& $python -m irrigation_edge_ai.modeling train --input datasets/tmg14/weather_2021_2025.csv --output-dir models/tmg23-seed-43 --preprocessing-dir data/processed/tmg23-seed-43 --seed 43
```

Dans `run_metrics.json`, relever le modèle sélectionné et son run
MLflow. Suivre la [procédure du registre](TMGROUP-42-model-registry.md)
pour enregistrer cette version. Vérifier les métriques de validation
selon TMGROUP-20, la provenance du dataset, le statut READY, le schéma,
l’unité et les prédictions de contrôle. Le test gelé reste réservé à
l’évaluation finale.

## Démonstration expérimentale reproductible

La recette entraîne deux versions sur le même snapshot. Elle vérifie
leur empreinte, leur intégrité et leurs runs distincts. Elle place la
seconde en candidate, vérifie le refus d’une promotion sans approbation,
puis configure l’alias champion dans un registre expérimental au nom
unique. Elle exerce le retour à la première version avec l’identifiant
du champion attendu et conserve l’identifiant d’audit du rollback.

```powershell
$env:RUN_MLFLOW_REGISTRY_INTEGRATION = "1"
& $python -m pytest -q -s tests/test_model_registry_integration.py
Remove-Item Env:RUN_MLFLOW_REGISTRY_INTEGRATION
```

Pour les deux versions, le test exporte le champion dans un fichier
local, charge ce fichier dans FastAPI avec les connexions bloquées et
vérifie ensuite `/health` et `/predict` sans connexion externe. Il compare
la version, le run source et la valeur de prédiction avec le Registry.
Conserver les lignes `edge_before_rollback`, `edge_after_rollback` et
`registry_demo` comme preuve. Le champion expérimental représente une
simulation. La promotion métier reste soumise aux validations et à
l’approbation documentées dans TMGROUP-42.

## Réinstaller l’export Edge après un rollback

Le changement d’alias dans MLflow et l’installation locale sont deux
actions. Une fois le rollback validé, réexporter la version active avec
la [procédure Edge](../edge/TMGROUP-24-25.md), installer le nouveau bundle
et redémarrer l’API. Vérifier dans `/health` le numéro attendu et dans
`/predict` la provenance et la valeur d’un exemple de référence. Conserver
le bundle précédent jusqu’à validation du nouveau.

## Validation locale de la recette

Sur un serveur MLflow 3.18.0 local et un jeu météo historique commun, le
test d’intégration a réussi. Les valeurs ci-dessous correspondent au
même exemple avant et après le retour arrière.

| Vérification | Avant rollback | Après rollback |
|---|---:|---:|
| Version Registry et version chargée sur Edge | 2 | 1 |
| Prédiction Edge J+1 | 4,802642 mm/jour | 4,776095 mm/jour |
| Écart entre prédictions avant et après export | 0 mm/jour | 0 mm/jour |

Ces valeurs sont des estimations du proxy agronomique. La recette utilise
un registre local créé pour la démonstration.
