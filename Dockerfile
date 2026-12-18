# Commissary v2 — Ultra-lean single-architecture (linux/amd64) Docker image
# Target build time: ~45-90s | Target idle RAM: ~60-150 MB

FROM node:24-slim AS frontend-builder
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    gosu \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY backend/ ./backend/
RUN pip install --no-cache-dir --no-compile .

COPY --from=frontend-builder /build/dist ./backend/static/

RUN useradd --create-home --shell /bin/bash --uid 1000 commissary && \
    mkdir -p /config /data /media /downloads && \
    chown -R commissary:commissary /app /config /data /media /downloads

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV COMMISSARY_CONFIG_DIR=/config \
    COMMISSARY_DATA_DIR=/data \
    COMMISSARY_HOST=0.0.0.0 \
    COMMISSARY_PORT=8080 \
    PUID=1000 \
    PGID=1000 \
    PYTHONUNBUFFERED=1

EXPOSE 8080
VOLUME ["/config", "/data", "/media", "/downloads"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/api/health || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
