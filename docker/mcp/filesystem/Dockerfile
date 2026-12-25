# mcp-filesystem: the official MCP filesystem server (stdio only) behind
# mcp-proxy, which serves it as streamable HTTP on :3100/mcp (and legacy SSE
# on /sse). The server only sees the directories passed on the command line.
# mcp_proxy_auth.py wraps mcp-proxy with bearer-token auth (MCP_AUTH_TOKEN,
# required; #164), the same wrapper as mcp-fetch. Build context is docker/mcp,
# bearer_auth.py is shared with the other servers.
FROM node:24.24.0-alpine

ARG SERVER_FILESYSTEM_VERSION=2.1.0
ARG MCP_PROXY_VERSION=0.14.0

RUN apk add --no-cache python3 tini \
 && python3 -m venv /opt/mcp-proxy \
 && /opt/mcp-proxy/bin/pip install --no-cache-dir "mcp-proxy==${MCP_PROXY_VERSION}" \
 && npm install -g --omit=dev "@modelcontextprotocol/server-filesystem@${SERVER_FILESYSTEM_VERSION}" \
 && npm cache clean --force

COPY fetch/mcp_proxy_auth.py common/bearer_auth.py /opt/mcp-auth/

USER node
WORKDIR /home/node
EXPOSE 3100

ENTRYPOINT ["/sbin/tini", "--", "/opt/mcp-proxy/bin/python", "/opt/mcp-auth/mcp_proxy_auth.py"]
CMD ["--host", "0.0.0.0", "--port", "3100", "--", "mcp-server-filesystem", "/data"]
