pipeline {
    agent {
        label 'irrigation-python'
    }

    options {
        skipDefaultCheckout(true)
        timestamps()
        timeout(time: 30, unit: 'MINUTES')
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
            }
        }

        stage('Setup Python') {
            steps {
                script {
                    env.CI_PYTHON = sh(
                        script: '''
                            for candidate in python3.11 python3; do
                                if command -v "$candidate" >/dev/null 2>&1; then
                                    printf '%s\\n' "$candidate"
                                    exit 0
                                fi
                            done
                            exit 1
                        ''',
                        returnStdout: true
                    ).trim()
                }
                sh '''
                    set -eu
                    "$CI_PYTHON" -c 'import sys; print("Python {}".format(sys.version.split()[0])); sys.version_info >= (3, 11) or sys.exit("Python 3.11+ is required")'
                    "$CI_PYTHON" -m venv .venv
                    .venv/bin/python -m pip install --disable-pip-version-check \
                        "pip==25.3" \
                        "setuptools==80.9.0" \
                        "ruff==0.14.4" \
                        "pytest==8.4.2" \
                        "build==1.3.0"
                    .venv/bin/python -m pip install --disable-pip-version-check \
                        --no-build-isolation -e ".[registry,edge,dashboard]"
                '''
            }
        }

        stage('Lint') {
            steps {
                sh '.venv/bin/ruff check src tests dashboard'
            }
        }

        stage('Tests') {
            steps {
                sh '''
                    set -eu
                    mkdir -p reports
                    .venv/bin/python -m pytest -q tests --junitxml=reports/pytest.xml
                '''
            }
        }

        stage('Model pipeline smoke') {
            steps {
                sh '''
                    set -eu
                    mkdir -p reports models/tmg28-smoke data/processed/tmg28-smoke
                    MLFLOW_HTTP_REQUEST_MAX_RETRIES=0 MLFLOW_HTTP_REQUEST_TIMEOUT=5 .venv/bin/python -m irrigation_edge_ai.modeling train \
                        --input datasets/tmg14/weather_2021_2025.csv \
                        --output-dir models/tmg28-smoke \
                        --preprocessing-dir data/processed/tmg28-smoke \
                        --seed 42
                    .venv/bin/python -m irrigation_edge_ai.modeling predict \
                        --input datasets/tmg14/weather_2021_2025.csv \
                        --model models/tmg28-smoke/selected_model.joblib \
                        --date 2025-06-05 \
                        --area-m2 10000 \
                        > reports/tmg28-prediction.json
                    .venv/bin/python -c 'import datetime, hashlib, json, pathlib, subprocess; dataset=pathlib.Path("datasets/tmg14/weather_2021_2025.csv"); prediction=json.loads(pathlib.Path("reports/tmg28-prediction.json").read_text(encoding="utf-8")); commit=subprocess.run(["git","rev-parse","HEAD"],check=True,capture_output=True,text=True).stdout.strip(); git_dirty=bool(subprocess.run(["git","status","--porcelain"],check=True,capture_output=True,text=True).stdout.strip()); proof={"ticket":"TMGROUP-28","executed_at_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"git_commit":commit,"git_dirty":git_dirty,"dataset_sha256":hashlib.sha256(dataset.read_bytes()).hexdigest(),"prediction":prediction}; pathlib.Path("reports/tmg28-smoke-proof.json").write_text(json.dumps(proof,ensure_ascii=False,indent=2,sort_keys=True)+chr(10),encoding="utf-8")'
                '''
            }
        }

        stage('Publish test results') {
            steps {
                junit testResults: 'reports/pytest.xml', allowEmptyResults: false
            }
        }

        stage('Archive CI artifacts') {
            steps {
                archiveArtifacts artifacts: 'reports/pytest.xml,reports/tmg28-prediction.json,reports/tmg28-smoke-proof.json', fingerprint: true
            }
        }
    }

    post {
        always {
            script {
                if (currentBuild.currentResult != 'SUCCESS' && fileExists('reports/pytest.xml')) {
                    junit testResults: 'reports/pytest.xml', allowEmptyResults: false
                }
            }
            deleteDir()
        }
        success {
            echo 'SUCCESS'
        }
        failure {
            echo 'FAILURE'
        }
        aborted {
            echo 'FAILURE'
        }
    }
}