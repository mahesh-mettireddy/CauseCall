# ==============================================================================
# Multi-Stage Dockerfile for CauseCall (Google Cloud Run & Local Compose Ready)
# Stage 1: Build React 18 / Tailwind UI
# Stage 2: Python 3.11 Slim Non-Root Backend & Unified Static Serving
# ==============================================================================

# ------------------------------------------------------------------------------
# Stage 1: UI Builder
# ------------------------------------------------------------------------------
FROM node:20-alpine AS ui-builder

WORKDIR /build/ui

COPY ui/package.json ui/package-lock.json ./
RUN npm ci

COPY ui/ ./
RUN npm run build

# ------------------------------------------------------------------------------
# Stage 2: Runtime Production Image
# ------------------------------------------------------------------------------
FROM python:3.11-slim AS production

ARG CAUSECALL_GIT_SHA=unknown

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
    CAUSECALL_GIT_SHA=${CAUSECALL_GIT_SHA}

LABEL org.opencontainers.image.title="CauseCall" \
      org.opencontainers.image.description="Voice-native incident engineer and verifiable evidentiary bridge" \
      org.opencontainers.image.revision="${CAUSECALL_GIT_SHA}"

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd -r -g 10001 causecall && useradd -r -u 10001 -g causecall -m -d /home/causecall -s /sbin/nologin causecall

WORKDIR /app

COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock

COPY api/ /app/api/
COPY causecall/ /app/causecall/
COPY engine/ /app/engine/
COPY profiles/ /app/profiles/
COPY data/clientrepo/ /app/data/clientrepo/
COPY data/clientrepo.bundle /app/data/clientrepo.bundle
COPY scripts/ /app/scripts/
COPY transfers-demo-app/artifacts/ /app/transfers-demo-app/artifacts/
COPY LICENSE NOTICE /app/
COPY --from=ui-builder /build/ui/dist /app/ui/dist

# Restore data/clientrepo/.git from bundle if stripped by .dockerignore/.gcloudignore
RUN if [ ! -d /app/data/clientrepo/.git ] && [ -f /app/data/clientrepo.bundle ]; then \
        git clone /app/data/clientrepo.bundle /tmp/clientrepo && \
        mv /tmp/clientrepo/.git /app/data/clientrepo/.git && \
        rm -rf /tmp/clientrepo && \
        git -C /app/data/clientrepo reset --hard HEAD; \
    fi && \
    git config --system --add safe.directory '*' && \
    mkdir -p /app/data/causecall /app/data/live && \
    chmod -R a+rX /app && \
    chown -R causecall:causecall /app/data

USER causecall

EXPOSE 8080

# Probe /healthz only so the shell stays alive even when optional providers are degraded
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT}/healthz || exit 1

CMD ["sh", "-c", "uvicorn api.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips=*"]
