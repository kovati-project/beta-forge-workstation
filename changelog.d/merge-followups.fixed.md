- Loadout assistant: an answer that stops at the token limit now ends with a note that it was cut
  off, with every provider. It used to look complete.
- With `mcp-fetch` and `mcp-browser` both in `DISABLED_SERVICES`, `mcp-relay` and `mcp-egress` show as
  opted out instead of stopped, as they only serve those two.
- `scripts/deploy-all.sh`: the summary also lists the warnings of a phase that then failed.
