# mcp-fetch: the official MCP fetch server (Python, stdio only) behind
# mcp-proxy, which serves it as streamable HTTP on :3103/mcp (and legacy SSE
# on /sse). Same bridge as mcp-filesystem. Separate venvs: the two pin
# different major versions of the mcp SDK.
# mcp_proxy_auth.py wraps mcp-proxy with bearer-token auth (MCP_AUTH_TOKEN,
# required; #138). Build context is docker/mcp, bearer_auth.py is shared with
# mcp-code-exec.
# egress_guard.py (#272) is loaded into the fetch server's own venv by a .pth
# line, so the fetch server can only connect to public addresses: no container
# on the Docker networks, no LAN, no loopback, no link-local/metadata. The
# mcp-proxy venv (which serves :3103) does not load it.
FROM python:3.12.16-slim

ARG MCP_SERVER_FETCH_VERSION=2026.10.28
ARG MCP_PROXY_VERSION=0.14.0

RUN apt-get update \
 && apt-get install -y --no-install-recommends tini \
 && rm -rf /var/lib/apt/lists/* \
 && python -m venv /opt/mcp-proxy \
 && /opt/mcp-proxy/bin/pip install --no-cache-dir "mcp-proxy==${MCP_PROXY_VERSION}" \
 && python -m venv /opt/fetch \
 && /opt/fetch/bin/pip install --no-cache-dir "mcp-server-fetch==${MCP_SERVER_FETCH_VERSION}" \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin mcp

COPY fetch/mcp_proxy_auth.py common/bearer_auth.py /opt/mcp-auth/
COPY fetch/egress_guard.py /tmp/egress_guard.py

# Install the guard, then check that a fresh interpreter of the fetch venv has
# it loaded (by the .pth, not imported by hand), or the build fails.
RUN site="$(/opt/fetch/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')" \
 && mv /tmp/egress_guard.py "$site/egress_guard.py" \
 && echo 'import egress_guard' > "$site/egress_guard.pth" \
 && /opt/fetch/bin/python -c "import socket; assert socket.socket.connect.__module__ == 'egress_guard', 'egress guard not loaded'"

USER mcp
WORKDIR /home/mcp
EXPOSE 3103

ENTRYPOINT ["/usr/bin/tini", "--", "/opt/mcp-proxy/bin/python", "/opt/mcp-auth/mcp_proxy_auth.py"]
CMD ["--host", "0.0.0.0", "--port", "3103", "--", "/opt/fetch/bin/mcp-server-fetch"]
