- `configs/open-webui/mcp-pipe.py` is gone. It handed each request back and never
  called a tool. Open WebUI connects to the MCP servers itself (Admin Settings >
  Integrations; `docs/runbooks/mcp-client-access.md`, "Open WebUI").
