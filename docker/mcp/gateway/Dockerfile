# The two containers between mcp-browser / mcp-fetch and everything else (#68).
# Those two sit on an internal network with no way out; only these can reach it:
#   relay   takes the calls clients make to mcp-browser:3101 and mcp-fetch:3103
#           and passes the bytes on. It holds no token and reads nothing.
#   egress  the forward proxy their outgoing requests go through. It refuses
#           every address that is not public (browser/egress-proxy.mjs, the same
#           code that filters inside mcp-browser).
# One target and one image tag each. Build context is docker/mcp. A change to
# browser/egress-proxy.mjs needs a new tag for mcp-egress AND mcp-browser in
# compose.agentic.yml, or hosts keep running the old image.
# Node's own modules only: nothing is installed.
FROM node:24.24.0-alpine3.25 AS base
WORKDIR /opt/mcp-gateway
USER node

FROM base AS relay
COPY gateway/relay.mjs ./
EXPOSE 3101 3103
ENTRYPOINT ["node", "/opt/mcp-gateway/relay.mjs"]

FROM base AS egress
COPY browser/egress-proxy.mjs gateway/egress.mjs ./
EXPOSE 3128
ENTRYPOINT ["node", "/opt/mcp-gateway/egress.mjs"]
