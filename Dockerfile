# ==============================================================================
# Decision 2027 — Elections Control HQ
# Multi-Stage Production Dockerfile (Python 3.12-slim + uv, Cloud Run ready)
# Target DockerHub Repository: pkmombasa/decision-2027:latest
# ==============================================================================

# --- Stage 1: Builder (resolve & compile dependencies with uv) ---
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Install build essentials only if native wheels need fallback
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copy dependency manifests first for optimal layer caching
COPY pyproject.toml uv.lock* ./

# Install production dependencies into /app/.venv
RUN uv sync --no-dev --no-install-project

# --- Stage 2: Runtime (minimal non-root production image) ---
FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="Decision 2027 — Elections Control HQ" \
      org.opencontainers.image.description="Kenya 2027 Electoral Command Center (50,000+ IEBC Polling Stations, RBAC, Three.js, Gemini AI)" \
      org.opencontainers.image.source="https://github.com/compusakenya-ux/tps2027" \
      org.opencontainers.image.vendor="pkmombasa"

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ENVIRONMENT=staging \
    COOKIE_SECURE=false \
    HOST=0.0.0.0 \
    PORT=8080 \
    DATABASE_URL="sqlite:////app/data/decision2027.db" \
    UPLOAD_DIR="/app/uploads" \
    ELECTION_DATE="2027-08-10" \
    MAX_VOTERS_PER_STATION="700" \
    MAX_NATIONAL_REGISTERED_VOTERS="27000000" \
    GCP_PROJECT_ID="pkmombasa" \
    DOCKERHUB_REPO="pkmombasa/decision-2027"

WORKDIR /app

# Create unprivileged system user and persistent runtime directories
RUN groupadd --gid 10001 appgroup \
    && useradd --uid 10001 --gid appgroup --shell /usr/sbin/nologin --create-home appuser \
    && mkdir -p /app/data /app/uploads \
    && chown -R appuser:appgroup /app

# Copy pre-built virtual environment from builder
COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv

# Copy application source, templates, static assets, and IEBC seed tooling
COPY --chown=appuser:appgroup app/ ./app/
COPY --chown=appuser:appgroup templates/ ./templates/
COPY --chown=appuser:appgroup static/ ./static/
COPY --chown=appuser:appgroup scripts/ ./scripts/
COPY --chown=appuser:appgroup data/seed/ ./data/seed/

USER appuser

# Cloud Run & Docker standard port
EXPOSE 8080

# Built-in HTTP healthcheck against /api/config (zero extra OS deps)
HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.getenv('PORT', '8080'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/config', timeout=3)" || exit 1

# Bootstrap IEBC dataset idempotently (~1.6s offline from 0.88MB seed) then launch single Uvicorn worker
CMD ["sh", "-c", "python scripts/import_iebc_data.py && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
