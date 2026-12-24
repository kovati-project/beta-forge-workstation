"""
Shared-secret bearer auth for the MCP HTTP servers (issue #138).

Used by mcp-code-exec (server.py), mcp-fetch and mcp-filesystem
(mcp_proxy_auth.py). Every request must carry ``Authorization: Bearer <token>``;
anything else is answered 401 before the MCP server sees it. Tokens are compared
in constant time, and the servers refuse to start without one (fail closed), so
a missing variable can never leave a server open.

Each server has its own token (#215). Inside a container:

* ``MCP_AUTH_TOKEN``: this server's token. compose.agentic.yml fills it from
  ``MCP_<SERVER>_TOKEN`` in docker/.env, else the shared ``MCP_AUTH_TOKEN``.
* ``MCP_LEGACY_TOKEN``: the shared ``MCP_AUTH_TOKEN``, also accepted so clients
  configured before #215 keep working, unless ``MCP_ACCEPT_LEGACY_TOKEN`` is off.

Pure ASGI, no dependencies beyond the standard library.
"""

import hashlib
import hmac
import logging
import os

ENV_VAR = "MCP_AUTH_TOKEN"
LEGACY_ENV_VAR = "MCP_LEGACY_TOKEN"
ACCEPT_LEGACY_ENV_VAR = "MCP_ACCEPT_LEGACY_TOKEN"
MIN_TOKEN_LENGTH = 16  # init-secrets.sh generates 64 hex characters
_ON = ("", "1", "true", "yes", "on")      # unset or empty: accept (upgrades keep working)
_OFF = ("0", "false", "no", "off")
_MAX_REPORTED_CLIENTS = 32

logger = logging.getLogger("mcp.auth")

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
            "start an unauthenticated MCP server (in docker/.env it is this server's "
            "MCP_<SERVER>_TOKEN, else MCP_AUTH_TOKEN; run scripts/init-secrets.sh)")
    return value


def legacy_token_from_env(environ=None, *, pop: bool = False) -> str:
    """The shared token to accept besides the server's own, or "" for none.

    A value of MCP_ACCEPT_LEGACY_TOKEN that is neither on nor off counts as off:
    someone who set it was most likely trying to turn the legacy token off.
    """
    environ = os.environ if environ is None else environ
    value = (environ.pop(LEGACY_ENV_VAR, "") if pop else environ.get(LEGACY_ENV_VAR, "")).strip()
    flag = environ.get(ACCEPT_LEGACY_ENV_VAR, "").strip().lower()
    if flag not in _ON:
        if flag not in _OFF:
            logger.warning("%s=%r is not 0 or 1; not accepting the shared token",
                           ACCEPT_LEGACY_ENV_VAR, flag)
        return ""
    return value if len(value) >= MIN_TOKEN_LENGTH else ""


def _digest(value: bytes) -> bytes:
    # Hash first so compare_digest sees equal-length inputs: neither the content
    # nor the length of the real token is observable through timing.
    return hashlib.sha256(value).digest()


class BearerAuthMiddleware:
    """ASGI middleware that rejects requests without the right bearer token."""

    def __init__(self, app, token: str, legacy_token: str = ""):
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(f"token must be at least {MIN_TOKEN_LENGTH} characters")
        self.app = app
        self._expected = _digest(token.encode())
        # A short one is ignored, never accepted; equal to the own token it adds nothing.
        self._legacy = (_digest(legacy_token.encode())
                        if len(legacy_token) >= MIN_TOKEN_LENGTH and legacy_token != token else None)
        self._legacy_clients = set()

    def _note_legacy(self, scope) -> None:
        """Say who still uses the shared token, once per client address, so it
        can be seen when MCP_ACCEPT_LEGACY_TOKEN=0 is safe. Never logs a token."""
        client = (scope.get("client") or ("unknown",))[0]
        if client not in self._legacy_clients and len(self._legacy_clients) < _MAX_REPORTED_CLIENTS:
            self._legacy_clients.add(client)
            logger.warning("client %s used the shared MCP_AUTH_TOKEN; give it this server's own "
                           "token, then set MCP_ACCEPT_LEGACY_TOKEN=0", client)

    def _authorized(self, scope) -> bool:
        for name, value in scope.get("headers", ()):
            if name == b"authorization":
                scheme, _, credential = value.partition(b" ")
                if scheme.lower() != b"bearer":
                    return False
                given = _digest(credential.strip())
                if hmac.compare_digest(given, self._expected):
                    return True
                if self._legacy is None or not hmac.compare_digest(given, self._legacy):
                    return False
                self._note_legacy(scope)
                return True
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
