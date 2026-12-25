FROM python:3.12.16-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY overseer ./overseer

# Runs unprivileged; the host directory mounted at /data/overseer must be
# writable by uid 10001 (deploy-phase11.sh sets that up).
RUN useradd --system --uid 10001 overseer && mkdir -p /data/overseer && chown overseer /data/overseer
USER overseer

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health', timeout=4)"
CMD ["python", "-m", "overseer", "serve"]
