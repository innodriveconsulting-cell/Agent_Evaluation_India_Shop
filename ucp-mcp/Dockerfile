# UCP catalog MCP server. Base image pinned by version and digest (multi-arch index).
FROM python:3.12.15-slim@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1 AS runtime

# SSL_CERT_FILE: psycopg[binary] bundles its own OpenSSL, which does not look in the Debian trust
# store, so sslrootcert=system fails certificate verification without it.
ENV PYTHONHASHSEED=0 \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src \
    UCP_SCHEMA_DIR=/app/schemas/ucp-2026-08-25 \
    UCP_INDEX_ROOT=/data/index

WORKDIR /app
COPY requirements.lock ./
RUN pip install --root-user-action=ignore -r requirements.lock

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin ucp \
    && mkdir -p /data/index && chown ucp:ucp /data/index
COPY schemas ./schemas
COPY src ./src
USER ucp

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=600s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
ENTRYPOINT ["python", "-m", "ucp_mcp"]
CMD ["serve"]

# Tests, golden check, sample and parameter study.
FROM runtime AS dev
HEALTHCHECK NONE
USER root
COPY requirements-dev.lock ./
RUN pip install --root-user-action=ignore -r requirements-dev.lock
COPY pyproject.toml ./
COPY scripts ./scripts
COPY tests ./tests
RUN chown -R ucp:ucp /app
USER ucp
ENTRYPOINT []
CMD ["python", "-m", "pytest", "-q"]
