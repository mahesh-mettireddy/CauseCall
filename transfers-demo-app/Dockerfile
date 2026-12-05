FROM python:3.11-slim

ARG SANDBOX_GIT_SHA=unknown

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8081 \
    CAUSECALL_GIT_SHA=${SANDBOX_GIT_SHA} \
    SANDBOX_DEFAULT_ARTIFACT=bad \
    SANDBOX_SQLITE_PATH=/app/data/sandbox_ledger.db \
    SANDBOX_LOGS_PATH=/app/data/sandbox_logs.jsonl

LABEL org.opencontainers.image.title="CauseCall Sandbox" \
      org.opencontainers.image.description="Isolated Transfers Sandbox Microservice for CauseCall" \
      org.opencontainers.image.revision="${SANDBOX_GIT_SHA}"

RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --system --create-home --uid 10001 appuser

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ /app/app/
COPY artifacts/ /app/artifacts/
COPY tests/ /app/tests/
COPY README.md /app/README.md

RUN mkdir -p /app/data && chmod -R a+rX /app && chown -R appuser:appuser /app/data

USER appuser

EXPOSE 8081

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD curl -f http://127.0.0.1:${PORT}/healthz || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips=*"]
