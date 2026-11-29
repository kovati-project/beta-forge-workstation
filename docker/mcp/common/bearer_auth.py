"""
Shared-secret bearer auth for the MCP HTTP servers (issue #138).

Used by mcp-code-exec (server.py) and mcp-fetch (mcp_proxy_auth.py). Every
request must carry ``Authorization: Bearer <MCP_AUTH_TOKEN>``; anything else is
answered 401 before the MCP server sees it. The token is compared in constant
time, and the servers refuse to start without one (fail closed), so a missing
variable can never leave a server open.

Pure ASGI, no dependencies beyond the standard library.
"""

import hashlib
import hmac
import os

ENV_VAR = "MCP_AUTH_TOKEN"
MIN_TOKEN_LENGTH = 16  # init-secrets.sh generates 64 hex characters

_BODY = b'{"error":"unauthorized"}'


def token_from_env(environ=None, *, pop: bool = False) -> str:
    """The configured token. Raises RuntimeError if it is missing or too short.

    ``pop`` removes it from the environment, so child processes do not inherit it.
    """
    environ = os.environ if environ is None else environ
    value = (environ.pop(ENV_VAR, "") if pop else environ.get(ENV_VAR, "")).strip()
    if len(value) < MIN_TOKEN_LENGTH:
        raise RuntimeError(
            f"{ENV_VAR} is unset or shorter than {MIN_TOKEN_LENGTH} characters; refusing to "
            "start an unauthenticated MCP server (run scripts/init-secrets.sh)")
    return value


def _digest(value: bytes) -> bytes:
    # Hash first so compare_digest sees equal-length inputs: neither the content
    # nor the length of the real token is observable through timing.
    return hashlib.sha256(value).digest()


class BearerAuthMiddleware:
    """ASGI middleware that rejects requests without the right bearer token."""

    def __init__(self, app, token: str):
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(f"token must be at least {MIN_TOKEN_LENGTH} characters")
        self.app = app
        self._expected = _digest(token.encode())

    def _authorized(self, scope) -> bool:
        for name, value in scope.get("headers", ()):
            if name == b"authorization":
                scheme, _, credential = value.partition(b" ")
                if scheme.lower() != b"bearer":
                    return False
                return hmac.compare_digest(_digest(credential.strip()), self._expected)
        return False

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind == "lifespan" or self._authorized(scope):
            await self.app(scope, receive, send)
        elif kind == "http":
            await send({"type": "http.response.start", "status": 401, "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_BODY)).encode()),
                (b"www-authenticate", b'Bearer realm="mcp"'),
            ]})
            await send({"type": "http.response.body", "body": _BODY})
        elif kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
