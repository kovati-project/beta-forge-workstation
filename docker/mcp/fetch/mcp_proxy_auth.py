"""
Entry point of mcp-fetch and mcp-filesystem: ``mcp-proxy`` with bearer-token
auth in front (#138, #164).

mcp-proxy 0.14.0 has no server-side auth option. It builds one Starlette app in
``mcp_proxy.mcp_server.run_mcp_server``, so this swaps that module's
``Starlette`` for a subclass that puts BearerAuthMiddleware on the app, then
runs mcp-proxy's own main(). Command line and behaviour are otherwise
identical. Pinned to mcp-proxy==0.14.0 in the Dockerfile; the test in
tests/test_auth_proxy.py fails if an upgrade stops applying the middleware.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mcp_proxy.mcp_server as proxy_server  # noqa: E402
from mcp_proxy.__main__ import main  # noqa: E402

from bearer_auth import BearerAuthMiddleware, legacy_token_from_env, token_from_env  # noqa: E402

# Read (and removed from the environment) before anything is spawned, so the
# fetch server child never inherits a token.
TOKEN = token_from_env(pop=True)
LEGACY_TOKEN = legacy_token_from_env(pop=True)


class AuthenticatedStarlette(proxy_server.Starlette):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_middleware(BearerAuthMiddleware, token=TOKEN, legacy_token=LEGACY_TOKEN)


proxy_server.Starlette = AuthenticatedStarlette

if __name__ == "__main__":
    sys.exit(main())
