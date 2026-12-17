# syntax=docker/dockerfile:1
# BusinessEdge AI backend. Build from backend/:  docker build -t businessedge-backend .

# --- Build: install pinned dependencies into a virtualenv ------------------------------
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements.txt .
# Optional: behind a TLS-inspecting proxy, pass its CA as a build secret
#   docker build --secret id=pip_ca,src=/path/to/ca.pem .
# It is used by pip during this step only and never stored in an image layer.
RUN --mount=type=secret,id=pip_ca,required=false \
    if [ -f /run/secrets/pip_ca ]; then export PIP_CERT=/run/secrets/pip_ca; fi; \
    pip install -r requirements.txt

# --- Runtime -------------------------------------------------------------------------
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    APP_ENV=production \
    LOG_JSON=true \
    # uvicorn reads these: worker processes, and which proxy addresses may set
    # X-Forwarded-* (set to your load balancer's address range).
    WEB_CONCURRENCY=2 \
    FORWARDED_ALLOW_IPS=127.0.0.1

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser
COPY --from=build /opt/venv /opt/venv
WORKDIR /srv
# Code is owned by root and read-only for the service user.
COPY app ./app

USER appuser
EXPOSE 8000
# Liveness only: /health touches no dependency. Point the platform's readiness check at
# /health/ready, which returns 503 while the database is unreachable.
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--no-server-header", "--timeout-graceful-shutdown", "30"]
