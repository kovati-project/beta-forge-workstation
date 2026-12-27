"""
mcp-fetch egress (#272) against the running container, by the CI workflow:

  docker exec -i -e T="$MCP_AUTH_TOKEN" mcp-fetch /opt/mcp-proxy/bin/python - < fetch_probe.py

Runs in the mcp-proxy venv (it has the mcp client; the fetch server's venv is
the one with the guard). Calls the real fetch tool on :3103: an internal URL
(mcp-filesystem) must fail and a public page must load, both through mcp-egress
(#68). Exit code 0 when both are as expected.
"""

import asyncio
import json
import os
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def fetch(url):
    headers = {"Authorization": "Bearer " + os.environ["T"]}
    async with streamablehttp_client("http://localhost:3103/mcp", headers=headers) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("fetch", {"url": url, "max_length": 2000})
            return res.isError, "\n".join(getattr(c, "text", "") for c in res.content)


async def main():
    internal = await fetch("http://mcp-filesystem:3100/mcp")
    public = await fetch("https://example.com/")
    print(json.dumps({"internal": internal, "public": public}, indent=1))
    ok = internal[0] and "unauthorized" not in internal[1] and not public[0] and "Example Domain" in public[1]
    return 0 if ok else 1


sys.exit(asyncio.run(asyncio.wait_for(main(), 120)))
