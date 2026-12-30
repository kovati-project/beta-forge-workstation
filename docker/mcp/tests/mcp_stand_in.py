"""
Stand-ins for the programs behind the MCP servers, for test_healthchecks.py.

  mcp_stand_in.py stdio-hung [--port N] a stdio MCP server that answers initialize
                                        (mcp-proxy asks once, at start) and then
                                        nothing: a server that hangs. It ends when
                                        its stdin closes (the proxy is gone); with
                                        --port it listens on 127.0.0.1:N until then,
                                        as a sign that it still runs
  mcp_stand_in.py http [--auth] ... --port N
                                        a working MCP server on 127.0.0.1:N
                                        (streamable HTTP), with the bearer check
                                        of the real servers if --auth
  mcp_stand_in.py http-hung ... --port N
                                        accepts connections on 127.0.0.1:N and
                                        never answers
  mcp_stand_in.py http-stuck RECORD ... --port N
                                        opens a session and then never answers
                                        tools/list; each DELETE of a session is
                                        written to the file RECORD as a line
                                        "DELETE <session id>"

The last --port wins, as in Playwright MCP (auth-proxy.mjs appends its own).
The working stdio server is ../fetch/tests/stub_server.py.
"""

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path


def _port(args):
    port = None
    for i, arg in enumerate(args):
        if arg == "--port" and i + 1 < len(args):
            port = int(args[i + 1])
        elif arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
    return port


def stdio_hung(port):
    if port:                                # a sign of life, for the tests; never accepted
        alive = socket.socket()
        alive.bind(("127.0.0.1", port))
        alive.listen()
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("method") == "initialize":
            print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}}, "serverInfo": {"name": "hung", "version": "1"}}}), flush=True)
    # stdin closed: the proxy is gone, so end too. mcp starts this program in a session
    # of its own, so the tests can't end it with the proxy's group.


def http(port, auth):
    import uvicorn
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings

    mcp = FastMCP("stand-in", transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=["127.0.0.1:*"]))

    @mcp.tool()
    def echo(text: str) -> str:
        """Gives back what it got."""
        return text

    app = mcp.streamable_http_app()
    if auth:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))
        from bearer_auth import BearerAuthMiddleware, token_from_env
        app.add_middleware(BearerAuthMiddleware, token=token_from_env(pop=True), legacy_token="")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def http_hung(port):
    listener = socket.create_server(("127.0.0.1", port))
    held = []
    while True:
        conn, _ = listener.accept()
        held.append(conn)                   # read nothing, answer nothing, close nothing
        threading.Thread(target=lambda c=conn: c.recv(1 << 20), daemon=True).start()


def http_stuck(port, record):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _answer(self, status, body=b"", headers=()):
            self.send_response(status)
            for name, value in (("Content-Length", str(len(body))), *headers):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if message.get("method") == "initialize":
                body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {
                    "protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                    "serverInfo": {"name": "stuck", "version": "1"}}}).encode()
                self._answer(200, body, (("Content-Type", "application/json"), ("Mcp-Session-Id", "stuck-session")))
            elif "id" not in message:
                self._answer(202)
            else:
                time.sleep(3600)            # tools/list: never answered

        def do_DELETE(self):
            with open(record, "a", encoding="utf-8") as f:
                f.write(f"DELETE {self.headers.get('Mcp-Session-Id')}\n")
            self._answer(200)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    mode, rest = sys.argv[1], sys.argv[2:]
    if mode == "stdio-hung":
        stdio_hung(_port(rest))
    elif mode == "http":
        http(_port(rest), "--auth" in rest)
    elif mode == "http-hung":
        http_hung(_port(rest))
    elif mode == "http-stuck":
        http_stuck(_port(rest), rest[0])
    else:
        sys.exit(f"unknown mode {mode}")
    os._exit(0)
