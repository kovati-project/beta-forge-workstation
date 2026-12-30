- The address filter of `mcp-browser` and `mcp-egress` gives up on a site that does not accept
  the connection within 10 seconds and answers 504 with a text that names the site, or the
  upstream proxy if that is what did not answer. Before, the browser waited until it gave up on
  its own, minutes later. A connection that has opened is not limited. The images are retagged
  `kovati/mcp-browser:v0.0.83-auth2-egress5` and `kovati/mcp-egress:3`, so
  `docker compose -f docker/compose.agentic.yml up -d mcp-browser mcp-egress` builds both.
- `mcp-filesystem`, `mcp-fetch`, `mcp-browser` and `mcp-code-exec` have a health check: it asks for
  the tool list through the server's proxy, with the server's token, so a server that hangs while
  its proxy still accepts connections shows as unhealthy in `docker ps` within about two minutes.
  Nothing restarts an unhealthy container.
