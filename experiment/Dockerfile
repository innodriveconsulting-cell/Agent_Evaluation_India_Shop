# Experiment layer (exp-server). Build context: the repo root; the image needs only experiment/
# and the researcher's inputs (registry/, experiments/), which compose also mounts read-only
# so a new request set or spec needs no rebuild (root .dockerignore sends nothing else).
#   docker compose -f experiment/docker-compose.yml build
FROM python:3.12.15-slim@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1 AS runtime

ENV PYTHONHASHSEED=0 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/experiment/src \
    RESEARCH_REGISTRY=/app/registry \
    EXP_BACKENDS_FILE=/app/experiment/backends.yaml

WORKDIR /app/experiment
COPY experiment/requirements.lock ./
RUN pip install --root-user-action=ignore --require-hashes -r requirements.lock

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin exp
COPY registry /app/registry
COPY experiments /app/experiments
COPY experiment/backends.yaml ./
COPY experiment/src ./src
COPY experiment/sql ./sql
USER exp
# Spec paths are relative to the repo root (experiments/<name>.yaml).
WORKDIR /app

ENTRYPOINT ["python", "-m", "exp_server"]
CMD ["--help"]

FROM runtime AS dev
USER root
WORKDIR /app/experiment
COPY experiment/requirements-dev.lock ./
RUN pip install --root-user-action=ignore --require-hashes -r requirements-dev.lock
COPY experiment/pyproject.toml ./
COPY experiment/tests ./tests
ENTRYPOINT []
CMD ["sh", "-c", "ruff check src tests && ruff format --check src tests && mypy && python -m pytest -q"]
