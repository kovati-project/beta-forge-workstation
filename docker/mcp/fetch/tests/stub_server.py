"""Stand-in for mcp-server-fetch in test_auth_proxy.py: a stdio MCP server."""

import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("stub")


@mcp.tool()
def env_names() -> list:
    """Names of the environment variables this process was started with."""
    return sorted(os.environ)


@mcp.tool()
def large() -> str:
    """An answer of 3 MB."""
    return "x" * 3_000_000


if __name__ == "__main__":
    mcp.run()
