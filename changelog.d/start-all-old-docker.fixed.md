- With a Docker older than 28, `scripts/start-all.sh` now starts n8n and the other services.
  Before, the network of `mcp-fetch` and `mcp-browser` could stop n8n from coming up with them.
  The two servers, `mcp-egress` and `mcp-relay` are left out (ones that already run are left as
  they are), the script says why, and it ends with an error until Docker is upgraded or both are
  in `DISABLED_SERVICES`. When Docker does not tell its version, it is asked again for a few
  seconds first.
