- The address filter of `mcp-browser` and `mcp-egress` no longer opens a connection for a client that
  left while the name was being looked up; such a connection stayed open until the site closed it.
  What the filter refuses is unchanged. The images are retagged `kovati/mcp-browser:v0.0.83-auth2-egress4`
  and `kovati/mcp-egress:2`, so `docker compose -f docker/compose.agentic.yml up -d mcp-browser mcp-egress`
  builds both.
