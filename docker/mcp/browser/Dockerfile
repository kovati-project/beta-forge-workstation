# mcp-browser: Playwright MCP (Microsoft's image, pinned) behind an
# authenticating reverse proxy (#164). Playwright MCP has no auth option, so
# auth-proxy.mjs is the entry point: it listens on :3101, requires
# `Authorization: Bearer $MCP_AUTH_TOKEN` (it exits without one), and forwards
# to Playwright MCP, which it starts bound to 127.0.0.1:3102 inside this
# container, so Playwright itself is never reachable on the Docker network.
# The proxy is Node because this image has node and no python.
#
# Egress (#272): the same process runs egress-proxy.mjs on 127.0.0.1:3104 and
# points Chromium at it (--egress-port), so the browser can only reach public
# addresses: no container on the Docker networks, no LAN, no loopback, no
# link-local/metadata. egress-browser.json, also forced on Playwright MCP, keeps
# WebRTC from sending UDP around that proxy. Code run in Playwright's Node process
# would not go through that filter, so browser_run_code_unsafe is removed from
# Playwright MCP at build time (disable-tools.cjs; the build fails if it cannot).
FROM mcr.microsoft.com/playwright/mcp:v0.0.83

COPY auth-proxy.mjs egress-proxy.mjs egress-browser.json /opt/mcp-auth/
COPY disable-tools.cjs /tmp/disable-tools.cjs

USER root
RUN node /tmp/disable-tools.cjs /app browser_run_code_unsafe && rm /tmp/disable-tools.cjs
USER node

# The base image's entrypoint is `tini -s -- node /app/cli.js --headless
# --browser chromium --no-sandbox`; the proxy runs that same command, and the
# compose `command:` adds Playwright options after it. Runs as the base
# image's user (node, uid 1000).
EXPOSE 3101

ENTRYPOINT ["/usr/bin/tini", "-s", "--", "node", "/opt/mcp-auth/auth-proxy.mjs", \
            "--listen-port", "3101", "--upstream-port", "3102", "--egress-port", "3104", "--", \
            "node", "/app/cli.js", "--headless", "--browser", "chromium", "--no-sandbox"]
