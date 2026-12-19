# Export du modèle et API locale J+1

TMGROUP-24 empaquette le pipeline scikit-learn déjà entraîné et son
prétraitement dans un fichier Joblib. Ce format conserve le pipeline du projet
avec ses variables numériques et catégorielles sur la cible de démonstration,
un PC sur CPU. Charger uniquement un fichier généré ou approuvé par l’équipe.
Joblib nécessite la même version de scikit-learn sur la cible. Conserver aussi
les versions de Python, NumPy, SciPy et Joblib du packaging pour reproduire
l’environnement. L’export vérifie les prédictions brutes avant et après
rechargement sur les exemples fournis avant de publier le fichier local.

TMGROUP-25 sert ce fichier avec FastAPI. Pendant une requête, le service utilise
le pipeline déjà chargé en mémoire. Il ne contacte aucun des services MLflow,
Kafka ou PostgreSQL. Le résultat est une estimation d’un proxy agronomique,
en mm/jour à J+1. L’appelant fournit les 24 variables calculées selon le contrat
de TMGROUP-16, dont la saison en texte. En production, l’appelant doit établir
que les données étaient disponibles à l’heure de la prévision.

## Préparation sur Windows PowerShell

Depuis la racine du dépôt, avec une version de Python compatible :

```powershell
py -3.12 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -e ".[edge]" pytest
& $python -m pytest -q tests/test_edge_api.py tests/test_modeling.py
```

### Export depuis le registre MLflow

Exécuter pendant le packaging, avec un registre accessible et un alias
champion déjà promu conformément à TMGROUP-42. Installer l’extra
`.[registry,edge]` dans l’environnement de packaging. Adapter l’URI et le nom
du modèle à l’environnement réel. L’API utilise ensuite le fichier local.

```powershell
$env:MLFLOW_TRACKING_URI = "http://127.0.0.1:5001"
& $python -m irrigation_edge_ai.edge_model --registry-model irrigation-j1-proxy --probes docs/edge/examples_j1.json --output models/edge.joblib
```

### Démonstration avec entraînement local

Ce chemin permet de vérifier l’export et l’API lorsque le champion du registre
n’est pas disponible. L’API identifie la provenance avec `source=local_training`.

```powershell
& $python -m irrigation_edge_ai.modeling train --input datasets/tmg14/weather_2021_2025.csv --output-dir models/tmg24-demo --preprocessing-dir data/processed/tmg24-demo
& $python -m irrigation_edge_ai.edge_model --training-model models/tmg24-demo/selected_model.joblib --probes docs/edge/examples_j1.json --output models/edge.joblib
```

## Tester l’API

```powershell
& $python -m uvicorn irrigation_edge_ai.edge_api:create_app --factory --host 127.0.0.1 --port 8000
```

Dans une deuxième fenêtre PowerShell, depuis la racine du projet :

```powershell
Invoke-RestMethod "http://127.0.0.1:8000/health"
$examples = Get-Content -Raw docs/edge/examples_j1.json | ConvertFrom-Json
$request = $examples[0] | ConvertTo-Json -Compress
Invoke-RestMethod "http://127.0.0.1:8000/predict" -Method Post -ContentType "application/json" -Body $request
```

La prédiction contient `prediction_mm_day`, `unit`, `horizon_days`,
`model_version` et `source`. Pour un modèle Registry, elle indique également
le registered model et le run source. Une variable absente, inconnue ou
invalide donne une réponse 422. Un export absent ou incompatible donne une
réponse 503. Redémarrer l’API après installation d’un nouvel export.

Pour vérifier le fonctionnement hors ligne sur Windows, couper la connexion
Internet après installation et packaging, puis répéter les deux requêtes via
`127.0.0.1`.

## Mesures de démonstration

```powershell
& $python scripts/benchmark_edge.py model models/edge.joblib docs/edge/examples_j1.json
& $python scripts/benchmark_edge.py api models/edge.joblib docs/edge/examples_j1.json
```

Mesures sur Linux x86-64 en simulation CPU, scikit-learn 1.8.0, Random Forest
entraînée localement, export de 325 054 octets. Les prédictions avant et après
export sont identiques sur trois exemples, à une tolérance absolue de
10⁻¹⁰ mm/jour. Chaque mesure suit cinq prédictions d’échauffement et comprend
200 prédictions. Le benchmark API exécute les requêtes ASGI dans le processus
et exclut le transport HTTP via une socket.

| Chemin | Médiane | P95 | Temps CPU par prédiction | RSS max échantillonnée |
|---|---:|---:|---:|---:|
| Pipeline local | 7,14 ms | 10,05 ms | 7,35 ms | 143,59 Mio |
| API ASGI | 11,70 ms | 18,76 ms | 12,25 ms | 145,89 Mio |

Le RSS représente le processus Python complet. Ces chiffres caractérisent
la simulation, dont les ressources diffèrent d’un matériel embarqué. Aucun
budget de ressources plus strict n’a été établi pour ce PC. Le format
conserve donc le modèle sélectionné sans quantification.

## Validation réelle du registre et de l’API

Validation exécutée le 2026-12-19 sur Linux, Python 3.14.4, MLflow 3.18.0 et
scikit-learn 1.10.0. Le registre local contenait l’alias `champion` version 1
du modèle `irrigation-j1-proxy-971f4637-experimental` (Random Forest). Cet
artefact Registry réel a été exporté vers un fichier temporaire; les trois
exemples ont conservé une parité exacte (`max_difference_mm_day = 0.0`),
pour un export de 480 657 octets.

Après l’export, l’API a été créée uniquement depuis le fichier local. Les
connexions de socket ont été bloquées pendant les requêtes :

- `GET /health` : HTTP 200, `status=ready`, version `1`.
- `POST /predict` avec le premier exemple : HTTP 200,
  `prediction_mm_day = 4.776094687858295`.

Le nom de production par défaut `irrigation-j1-proxy` n’avait pas d’alias
`champion` dans ce registre. La validation ci-dessus porte donc explicitement
sur un champion expérimental; elle ne certifie pas un champion de production.

Vérifications exécutées sur la branche :

- `ruff check src tests` : réussi, `All checks passed!`.
- `python -m pytest -q tests` : 99 réussis, 4 ignorés, 2 avertissements de
  dépréciation (Starlette/httpx et SQLAlchemy).
