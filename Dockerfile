
# Image officielle Python 3.11 slim-bookworm, figée par digest.
FROM python:3.11-slim-bookworm@sha256:a83ba18aef0f865b1a4a611c2cf460fe446f2795673bbb9fe43be570439e3b39 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN python -m pip install --no-cache-dir setuptools==80.9.0

COPY pyproject.toml README.md ./
COPY src/ ./src/

# Installation du projet et de ses dépendances.
RUN python -m pip install --no-cache-dir -e .

COPY tests/ ./tests/

# Exécution sans privilèges root.
USER 10001:10001

FROM base AS dashboard

COPY dashboard/ ./dashboard/
COPY datasets/tmg14/weather_2021_2025.csv ./datasets/tmg14/weather_2021_2025.csv

USER root
RUN python -m pip install --no-cache-dir '.[dashboard]'
USER 10001:10001

EXPOSE 8501

CMD ["streamlit", "run", "dashboard/app.py", "--server.address=0.0.0.0", "--server.port=8501"]

FROM base AS runtime

CMD ["python", "-m", "irrigation_edge_ai"]
