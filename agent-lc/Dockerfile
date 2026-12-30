# LangChain agent backend. Build context: the repo root; the image needs only agent-lc/ and
# the shared data files in registry/ (root .dockerignore sends nothing else).
#   docker compose -f agent-lc/docker-compose.yml build
FROM python:3.12.15-slim@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1 AS runtime

ENV PYTHONHASHSEED=0 \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AGENT_SCHEMA=agent_lc_v1 \
    PYTHONPATH=/app/agent-lc/src \
    RESEARCH_REGISTRY=/app/registry

WORKDIR /app/agent-lc
COPY agent-lc/requirements.lock ./
RUN pip install --root-user-action=ignore --require-hashes -r requirements.lock

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin agent
COPY registry /app/registry
COPY agent-lc/src ./src
COPY agent-lc/sql ./sql
USER agent

ENTRYPOINT ["python", "-m", "agent_lc"]
CMD ["--help"]

FROM runtime AS dev
USER root
COPY agent-lc/requirements-dev.lock ./
RUN pip install --root-user-action=ignore --require-hashes -r requirements-dev.lock
COPY agent-lc/pyproject.toml ./
COPY agent-lc/tests ./tests
COPY contract/agent-contract@2 /app/contract/agent-contract@2
ENTRYPOINT []
CMD ["sh", "-c", "ruff check src tests && ruff format --check src tests && mypy && python -m pytest -q"]
