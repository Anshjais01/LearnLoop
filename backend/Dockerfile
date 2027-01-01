# Multi-stage Dockerfile for Kramet Learn API and Background Worker.
# Pinned to Debian Bookworm on BOTH Node and Python stages so /usr/local/bin/node
# shares the exact glibc/libstdc++ ABI with the runtime stage.

FROM node:20-bookworm-slim AS extractor-builder
WORKDIR /build/extractor
COPY extractor/package.json extractor/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts
COPY extractor/extract.mjs ./
COPY extractor/src ./src

FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    NODE_ENV=production

# Copy Node.js 20 runtime binary and verify compatibility with Bookworm glibc.
COPY --from=extractor-builder /usr/local/bin/node /usr/local/bin/node
RUN node --version

# Install uv for deterministic frozen lockfile installs.
COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /usr/local/bin/uv

WORKDIR /app

# Create non-root runtime user.
RUN useradd --create-home --shell /usr/sbin/nologin appuser

# Install Python runtime dependencies (including optional transcripts extra).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --extra transcripts
RUN uv run python -c "import youtube_transcript_api; print('youtube-transcript-api OK')"

# Copy application code, Alembic migrations, and isolated Node extractor.
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY --from=extractor-builder /build/extractor /app/extractor

RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# Default command runs the FastAPI API container.
# For the dedicated Azure Container Apps worker container, override CMD with:
#   python -m app.workers.job_worker
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
