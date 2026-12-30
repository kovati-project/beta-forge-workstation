- The address filter of `mcp-browser` and `mcp-egress` gives up on a site that does not accept
  the connection within 10 seconds and answers 504 with a text that names the site, or the
  upstream proxy if that is what did not answer. Before, the browser waited until it gave up on
  its own, minutes later. A connection that has opened is not limited. The images are retagged
  `kovati/mcp-browser:v0.0.83-auth2-egress5` and `kovati/mcp-egress:3`, so
  `docker compose -f docker/compose.agentic.yml up -d mcp-browser mcp-egress` builds both.
- `mcp-fetch` says that a site did not accept a connection in time when the egress proxy gives up
  on it, for `http://` and `https://` pages, instead of passing the proxy's 504 off as the site's
  answer or as a fault of the proxy. When the proxy could not reach the proxy after it, the text
  says that this is not the site's fault. The image is retagged
  `kovati/mcp-fetch:2026.10.28-auth2-egress4-locked-limits6`.
- `mcp-filesystem`, `mcp-fetch`, `mcp-browser` and `mcp-code-exec` have a health check: it asks for
  the tool list through the server's proxy, with the server's token, so a server that hangs while
  its proxy still accepts connections shows as unhealthy in `docker ps` within about two minutes.
  A check ends the session it opened, also when it fails.
  Nothing restarts an unhealthy container.
