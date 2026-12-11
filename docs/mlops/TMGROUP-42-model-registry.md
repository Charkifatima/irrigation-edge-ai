# TMGROUP-42 — Model Registry gouverné

## État et périmètre

Le tracking TMGROUP-22 enregistre les résultats d'entraînement dans
`Irrigation-Proxy-Forecasting`. Le Registry est distinct : il conserve des
versions chargeables `MLflow Model`, auxquelles des alias mobiles tels que
`candidate` et `champion` peuvent pointer.

`model/selected_model.joblib` du tracking est un dictionnaire joblib, pas un
MLflow Model. `model_registry.register_trained_run` vérifie le run réel, son
rapport et son dictionnaire, télécharge le pipeline entraîné puis le journalise
avec `mlflow.sklearn.log_model`. Le modèle Registry contient un fichier
`MLmodel`, un flavor sklearn/pyfunc, une signature explicite et un exemple de
24 colonnes. Les colonnes numériques conservent leur ordre, `season` reste une
catégorie texte, et la sortie est un nombre en mm/jour.

Avec MLflow 3.x, la publication utilise directement `model_uri` et `model_id`
retournés par `log_model`; `artifact_path` n'est pas un chemin relatif au run.
La sérialisation utilise `skops==0.16.0` avec une liste explicite de types de
confiance, sans repli automatique sur pickle.

Le modèle prédit `net_irrigation_proxy_mm_day`, un proxy agronomique simulé,
pas une mesure terrain ni un conseil certifié. La sélection des modèles
d'entraînement ne consulte que les métriques de validation 2024; le test 2025
ne sert jamais à choisir ni promouvoir une version.

**TMGROUP-20 est un prérequis métier à la promotion officielle.** Tant que la
décision de sélection de TMGROUP-20 n'a pas été livrée et vérifiée, une
approbation candidate et un champion métier ne doivent pas être créés. Le
nom `irrigation-j1-proxy-experimental` et tout alias `champion` utilisé dans
le test d'intégration sont strictement non-production.

## Prérequis et service léger

Le projet utilise MLflow serveur `3.18.0`, client Registry complet
`mlflow==3.18.0`, scikit-learn et joblib. L'extra existant `.[mlflow]` reste
le client léger de tracking; `.[registry]` installe les dépendances
nécessaires pour produire et charger un MLflow Model, dont `skops==0.16.0`.

Depuis la racine du dépôt, démarrer seulement le profil MLflow :

```bash
docker compose --profile mlops config -q
docker compose --profile mlops up -d --wait mlflow
python3 -m pip install -e ".[registry]"
```

Le serveur hôte par défaut est `http://127.0.0.1:5001`; dans un conteneur,
utiliser `http://mlflow:5000`. Le backend SQLite et les artefacts résident
dans les volumes `mlflow-data` et `mlflow-artifacts`. Ne pas supprimer ces
volumes; arrêter sans perte de données avec
`docker compose --profile mlops down` (jamais `down -v`). Vérifier que le
serveur répond avant de poursuivre :

```bash
curl --fail http://127.0.0.1:5001/health
```

## Entraîner deux fois et enregistrer deux versions

Chaque exécution entraîne véritablement les trois modèles et choisit
l'algorithme retenu par MAE sur la validation. Les dossiers séparés évitent
d'écraser les artefacts locaux; les seeds distinctes font partie des
métadonnées et hyperparamètres des runs.

```bash
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m irrigation_edge_ai.modeling train \
  --input datasets/tmg14/weather_2021_2025.csv \
  --output-dir models/tmg42-seed-42 \
  --preprocessing-dir data/processed/tmg42-seed-42 \
  --seed 42

MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m irrigation_edge_ai.modeling train \
  --input datasets/tmg14/weather_2021_2025.csv \
  --output-dir models/tmg42-seed-43 \
  --preprocessing-dir data/processed/tmg42-seed-43 \
  --seed 43
```

Pour chaque sortie, relever dans `run_metrics.json` l'algorithme retenu et
le `run_id` correspondant à
`mlflow.runs[selected_model].run_id`. Vérifier `status=logged`, des runs
`FINISHED`, le SHA dataset, le commit, les métriques, et l'artefact
`model/selected_model.joblib`. Les autres deux runs de chaque entraînement
n'ont pas d'artefact modèle sérialisé et ne peuvent pas être enregistrés.
Ne pas supposer que le même algorithme est retenu pour les deux seeds.

Enregistrer chaque run sélectionné sous le même registered model. Remplacer
les marqueurs par les `run_id` réellement obtenus, sans les coder dans le
code :

```bash
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m irrigation_edge_ai.model_registry register \
  --run-id RUN_ID_SEED_42 --name irrigation-j1-proxy
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m irrigation_edge_ai.model_registry register \
  --run-id RUN_ID_SEED_43 --name irrigation-j1-proxy

.venv/bin/python -m irrigation_edge_ai.model_registry versions \
  --name irrigation-j1-proxy
.venv/bin/python -m irrigation_edge_ai.model_registry inspect 1 \
  --name irrigation-j1-proxy
```

Une version est refusée si son run n'est pas `FINISHED` et
`real-model-training`, si le fichier modèle ou rapport manque, ou si
l'algorithme, seed, commit, SHA-256, métriques, unité, cible ou schéma
divergent. Chaque version indique à la fois le run d'empaquetage MLflow (sa
source MLflow Model) et le véritable run d'entraînement d'origine.

## Candidate et promotion

Placer une version vérifiée en candidate crée un événement de gouvernance et
laisse son approbation en attente :

```bash
.venv/bin/python -m irrigation_edge_ai.model_registry candidate 2 \
  --name irrigation-j1-proxy --by "IDENTIFIANT_RELECTEUR"
```

Après livraison et vérification de la décision TMGROUP-20, noter cette
référence au moment d'approuver. La commande refuse une approbation dont la
référence n'identifie pas explicitement TMGROUP-20 :

```bash
.venv/bin/python -m irrigation_edge_ai.model_registry candidate 2 \
  --name irrigation-j1-proxy --by "IDENTIFIANT_APPROBATEUR" \
  --approval-status approved \
  --approval-reference "TMGROUP-20: référence de décision vérifiée"
```

La promotion requiert la version candidate approuvée, le même approbateur,
la même référence, les métriques de validation, le schéma et l'intégrité.
Elle exige aussi la version champion précédemment observée (`none` pour le
premier champion; ne pas fournir d'autre valeur). Le promoteur et
l'approbateur sont audités séparément :

```bash
.venv/bin/python -m irrigation_edge_ai.model_registry promote 2 \
  --name irrigation-j1-proxy \
  --approved-by "IDENTIFIANT_APPROBATEUR" \
  --by "IDENTIFIANT_OPERATEUR" \
  --decision-reference "TMGROUP-20: référence de décision vérifiée"
```

L'alias MLflow n'offre pas d'opération compare-and-swap. Les changements
d'alias doivent donc être exécutés par un seul opérateur à la fois; vérifier
la version attendue immédiatement avant la commande et vérifier le résultat
immédiatement après. La commande détecte un alias déjà modifié, et les
événements de promotion/rollback conservent l'acteur, la date UTC et les
versions avant/après dans l'expérience
`Irrigation-Proxy-Registry-Governance`.

## Charger, inférer et restaurer

Le chargement résout uniquement `models:/irrigation-j1-proxy@champion`.
Si l'alias manque, la commande échoue explicitement; elle ne choisit jamais
la dernière version.

```bash
.venv/bin/python -m irrigation_edge_ai.model_registry predict \
  --name irrigation-j1-proxy \
  --input datasets/tmg14/weather_2021_2025.csv \
  --date 2024-06-05 --area-m2 10000
```

La sortie indique le numéro de version, le run d'entraînement source, la
prédiction en mm/jour et son volume correspondant en L/jour pour la surface
demandée. Les 24 variables sont construites par le même générateur météo et
passées dans le même ordre que `modeling predict`; `season` n'est pas
convertie en valeur numérique.

Le rollback exige un champion actuel, une version cible plus ancienne
`READY`, un jeu d'artefacts intègre, le schéma attendu et une prédiction de
sonde réussie avant de déplacer l'alias :

```bash
.venv/bin/python -m irrigation_edge_ai.model_registry rollback 1 \
  --name irrigation-j1-proxy \
  --by "IDENTIFIANT_OPERATEUR" \
  --expected-current-version 2
```

Le résultat fournit le run d'entraînement source et la valeur de la sonde,
puis un événement de gouvernance enregistre le rollback. Une version absente,
non saine, incompatible ou plus récente ne peut pas être la cible.

## Tests et preuve serveur

Les tests unitaires emploient un faux client et n'ont besoin ni réseau ni
serveur. Le test d'intégration opt-in entraîne réellement deux pipelines avec
les seeds 42 et 43, les enregistre dans un modèle expérimental portant un
nom unique, crée `candidate`, ajoute un alias champion de démonstration, fait
une inférence puis restaure la première version et réinfère :

```bash
.venv/bin/python -m pytest -q tests/test_model_registry.py \
  tests/test_model_registry_integration.py

RUN_MLFLOW_REGISTRY_INTEGRATION=1 \
MLFLOW_TRACKING_URI=http://127.0.0.1:5001 \
  .venv/bin/python -m pytest -q -s \
  tests/test_model_registry_integration.py
```

Le test affiche les run IDs réels, versions, prédictions et preuve de
rollback; il ne calcule aucun score sur le test gelé 2025 et ne touche pas
au registered model officiel. Pour une preuve durable, conserver cette
sortie et les IDs de versions dans le dossier de livraison, puis redémarrer
le conteneur sans supprimer les volumes et vérifier que versions et alias
expérimentaux persistent. Ne publier ni capture contenant secrets ni
identifiants sensibles.

## Limites de livraison

Une exécution sans serveur, sans dépendances `.[registry]`, ou sans accès au
dataset peut valider les tests unitaires, mais ne prouve pas l'existence de
versions Registry réelles. En l'absence de serveur actif, deux run IDs,
numéros/URI de versions, captures et résultat d'inférence ne doivent pas être
déclarés comme obtenus. La promotion du modèle métier reste conditionnelle à
la décision documentée de TMGROUP-20; le Registry ne modifie pas le choix du
modèle de base ni ne déploie de modèle sur l'edge.
