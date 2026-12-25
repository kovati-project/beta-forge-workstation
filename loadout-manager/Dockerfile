FROM python:3.12.16-slim

WORKDIR /app

# Install Docker CLI + Compose plugin so subprocess calls to `docker compose` work
# DL4006: without pipefail a failed curl still fails the build, as gpg exits 2 on empty
# input; the other pipe starts with echo. SC2086: the escaped quotes put literal quotes
# around the codename in docker.list, which apt strips; a codename has nothing to split.
# hadolint ignore=DL4006,SC2086
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg \
       | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
    && chmod a+r /etc/apt/keyrings/docker.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
       https://download.docker.com/linux/debian \
       $(. /etc/os-release && echo \"$VERSION_CODENAME\") stable" \
       | tee /etc/apt/sources.list.d/docker.list > /dev/null \
    && apt-get update && apt-get install -y --no-install-recommends \
       docker-ce-cli docker-compose-plugin \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -f docker

# Install Python dependencies: requirements.txt is a lock with exact pins and the
# sha256 of every file, generated from requirements.in by lock.sh (#361, #374).
# --require-hashes refuses any file whose hash is not in the lock.
COPY requirements.txt .
RUN pip install -q --no-cache-dir --require-hashes -r requirements.txt

# Copy application
COPY main.py config.py profiles.yaml ./
COPY api/ ./api/

# Copy React build output (built by deploy-ui.sh before docker build)
COPY static/ ./static/

# Docker marks the container unhealthy when the API stops answering (#289).
# /health needs no credentials; 127.0.0.1 passes the Host allowlist.
# DL3025 is about signals reaching the main process; this is a short-lived check.
# hadolint ignore=DL3025
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8800/health', timeout=8)"

# Run
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8800"]
