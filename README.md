# Irrigation Edge AI

Prévision des besoins en irrigation par IA à l’edge — projet Master IA et Systèmes Embarqués.

## État du projet

Le socle Python et le simulateur CPU sont disponibles sur `main`. Le simulateur produit 20 mesures synthétiques JSONL. La V0.1 intégrée vise à publier ces 20 mesures dans Kafka, les lire avec le consumer ETL et les stocker dans PostgreSQL. Ces services restent à intégrer.

- [Diagrammes et contrat de données](docs/architecture.md)
- [CI Jenkins : Ruff et Pytest](docs/JENKINS_CI.md)
- [Décisions d’architecture sur Confluence](https://dataopsfsa.atlassian.net/wiki/spaces/IRRIG/pages/5570561)

## Démo locale sur un PC de 8 Go

Prérequis Docker sous Ubuntu · Git, Docker Engine démarré et Docker Compose v2. Le premier build demande Internet. La démo utilise le CPU et des données synthétiques.

```bash
git clone https://github.com/Charkifatima/irrigation-edge-ai.git
cd irrigation-edge-ai
docker compose config -q
docker compose build dev
docker compose run --rm dev python -m unittest discover -s tests -v
docker compose run --rm edge-sim
```

Résultat attendu · six tests réussis, puis 20 lignes JSON et arrêt automatique. Chaque service est plafonné à 256 Mio et 1 CPU. Exécuter les commandes successivement pour limiter la charge. Les services centraux seront lancés selon l’étape de démonstration. Pour la future V0.1, seuls Kafka, PostgreSQL et le consumer seront nécessaires en plus du producteur. Le [guide Docker](docs/DOCKER.md) détaille la capture JSONL et la configuration pour Docker Snap.

### Exécution avec Python

Utiliser Python 3.11 ou supérieur avec `pip` et `venv`. Sous Ubuntu, installer le paquet `python3-venv` correspondant si `ensurepip` manque. Depuis la racine du dépôt cloné :

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
python -m irrigation_edge_ai.simulator --count 20 --seed 42 --interval 0
```

### Collecte météo historique Open-Meteo

Le collecteur utilise l’API historique officielle Open-Meteo et le modèle de
réanalyse ERA5. Les coordonnées par défaut (33.5731, -7.5898, Casablanca)
sont des coordonnées de démonstration configurables, pas celles d’une parcelle
validée. La parcelle, sa culture et les coordonnées réelles restent à confirmer.
Les fichiers sont enregistrés dans `data/raw/open_meteo/`, dossier ignoré par Git.
La commande ne démarre aucun service Kafka, PostgreSQL ou Airflow.

```bash
python -m irrigation_edge_ai.weather_collect \
  --latitude 33.5731 --longitude -7.5898 \
  --start-date 2024-06-01 --end-date 2024-06-07
```

Le cache est propre à chaque jeu de paramètres. Pour reconstruire le CSV à
partir du JSON déjà téléchargé, sans accès réseau :

```bash
python -m irrigation_edge_ai.weather_collect \
  --latitude 33.5731 --longitude -7.5898 \
  --start-date 2024-06-01 --end-date 2024-06-07 --offline
```

Chaque cache contient `response.json` (réponse brute), `weather.csv` (une ligne
par jour) et `metadata.json` (paramètres, coordonnées demandées et retournées,
période, fuseau, unités, téléchargement UTC et checksum SHA-256). Le CSV fournit
les températures moyenne/minimale/maximale (°C), l’humidité relative moyenne
journalière (%) calculée depuis les valeurs horaires, les heures d’humidité
manquantes, les précipitations (mm/jour), le vent maximal à 10 m (km/h), le
rayonnement solaire journalier (MJ/m²/jour), l’ET0 FAO-56 (mm/jour) et
`missing_variables`, qui liste explicitement les valeurs ou heures manquantes.
L’API agrège ses variables journalières sur 24 heures ; l’humidité journalière
est la moyenne des observations horaires disponibles. Le modèle ERA5 est
une réanalyse sur grille d’environ 0,25° (~25 km), et non une observation de la
parcelle. Ce collecteur ne demande pas d’humidité du sol.

L’accès gratuit Open-Meteo est réservé à l’usage non commercial, sans garantie
de disponibilité ; les quotas publiés sont de 600 appels/minute, 5 000/heure,
10 000/jour et 300 000/mois. Les requêtes couvrant plus de 2 semaines ou plus de
10 variables peuvent compter comme plusieurs appels. Vérifier les conditions et
quotas à jour sur [la page tarifaire Open-Meteo](https://open-meteo.com/en/pricing).
Créditer Open-Meteo et ses sources de données (licence CC BY 4.0), et signaler
toute modification. Les données synthétiques du simulateur restent distinctes
des données réelles de réanalyse.

## Organisation

| Chemin | Rôle |
|---|---|
| `src/irrigation_edge_ai/` | Package Python du projet |
| `tests/` | Tests automatisés |
| `data/` | Règles de gestion et dossiers de données locales |
| `docs/CONTRIBUTING.md` | Conventions de branches, commits et revues |
| `docs/JENKINS_CI.md` | Configuration de la CI Jenkins et intégration GitHub |
| `.github/pull_request_template.md` | Modèle commun de Pull Request |
| `pyproject.toml` | Métadonnées et installation du package |
| `.gitignore` | Exclusion des environnements, secrets et données générées |

## Contribution

Lire [les conventions de l’équipe](docs/CONTRIBUTING.md). Chaque changement passe par une branche liée à un ticket Jira puis une Pull Request vers `main`, relue par un autre équipier.

Ne jamais commiter les fichiers `.env`, mots de passe, clés privées ou données locales. Les dossiers `data/raw/` et `data/processed/` sont ignorés, sauf leurs fichiers `.gitkeep`.
