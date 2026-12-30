"""
Entry point of mcp-fetch and mcp-filesystem: ``mcp-proxy`` with bearer-token
auth in front (#138, #164).

mcp-proxy 0.14.0 has no server-side auth option. It builds one Starlette app in
``mcp_proxy.mcp_server.run_mcp_server``, so this swaps that module's
``Starlette`` for a subclass that puts BearerAuthMiddleware on the app, then
runs mcp-proxy's own main(). It also releases each answer on /mcp once it has
been handed on, see released_answers(), and keeps a cancelled call from stopping
the connection to the server, see answers_after_a_cancel(), or the session of its
client, see one_answer_per_call() and leave_the_call(). Command line and behaviour are otherwise
identical. Pinned to mcp-proxy==0.14.0 in the Dockerfile; tests/test_auth_proxy.py
fails if an upgrade stops applying one of these.
"""

import contextlib
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio  # noqa: E402
import mcp_proxy.mcp_server as proxy_server  # noqa: E402
from mcp.client.session import ClientSession  # noqa: E402
from mcp.server.streamable_http import StreamableHTTPServerTransport  # noqa: E402
from mcp.shared.message import SessionMessage  # noqa: E402
from mcp.shared.session import RequestResponder  # noqa: E402
from mcp.types import JSONRPCMessage, JSONRPCNotification, JSONRPCResponse  # noqa: E402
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


def released_answers(connect):
    """StreamableHTTPServerTransport.connect(), with a small message after each answer.

    The loop that hands out the messages of a session keeps the last one until the next
    arrives. This one takes its place. It answers a request that nobody made, so the SDK
    drops it and no client ever sees it.
    """
    filler = SessionMessage(JSONRPCMessage(JSONRPCResponse(jsonrpc="2.0", id=str(uuid.uuid4()), result={})))

    @contextlib.asynccontextmanager
    async def connected(transport):
        async with connect(transport) as (read_stream, write_stream):
            send = write_stream.send

            async def send_and_release(message):
                await send(message)
                if not isinstance(message.message.root, JSONRPCNotification):
                    # Shielded: a client may cancel its call just now, and a cancel that is felt here
                    # would end the session. The limit is for a loop that is stuck.
                    with (contextlib.suppress(anyio.ClosedResourceError, anyio.BrokenResourceError),
                          anyio.move_on_after(1, shield=True)):
                        await send(filler)

            write_stream.send = send_and_release
            yield read_stream, write_stream

    return connected


StreamableHTTPServerTransport.connect = released_answers(StreamableHTTPServerTransport.connect)


def answers_after_a_cancel(handle_response):
    """ClientSession._handle_response(), for an answer whose call is cancelled as it arrives.

    All clients share one ClientSession to the server. Handing on an answer that nobody
    waits for any more raises one of these errors, which the session takes for the end of
    the connection: it stopped reading, and every later call failed.
    """
    async def handled(session, message):
        with contextlib.suppress(anyio.ClosedResourceError, anyio.BrokenResourceError):
            await handle_response(session, message)

    return handled


ClientSession._handle_response = answers_after_a_cancel(ClientSession._handle_response)


def one_answer_per_call(respond):
    """RequestResponder.respond(), for a call that is cancelled once its result is there.

    The cancel has already answered the call. A second answer is an AssertionError in the
    SDK, which ended the session of that client.
    """
    async def responded(responder, response):
        if not responder.cancelled:
            await respond(responder, response)

    return responded


RequestResponder.respond = one_answer_per_call(RequestResponder.respond)


def leave_the_call(responder, *error):
    """RequestResponder.__exit__(), which also passes on that the cancel ends here.

    The SDK drops what the cancel scope returns. A cancel that comes while the answer is
    being sent then went on to the session of that client and ended it, without a log line.
    """
    try:
        if responder._completed:
            responder._on_complete(responder)
    finally:
        responder._entered = False
        ends_here = responder._cancel_scope.__exit__(*error)
    return ends_here


RequestResponder.__exit__ = leave_the_call

if __name__ == "__main__":
    sys.exit(main())
