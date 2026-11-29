"""
Stand-in for Playwright MCP in test_auth_proxy.py: a small HTTP server that
takes ``--host`` and ``--port`` on its command line (the last one wins, like
Playwright's option parser) and reports what it received.

  POST /mcp  -> JSON: the command line, the Host and Authorization headers it
                saw, the names of its environment variables, the body length
  GET /sse   -> an SSE stream: one event now, a second after a pause
"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAUSE = 1.0


def _option(name, default):
    value = default
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            value = args[i + 1]
        elif arg.startswith(name + "="):
            value = arg.split("=", 1)[1]
    return value


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            data = b""
            while True:
                size = int(self.rfile.readline().strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline()
                    return data
                data += self.rfile.read(size)
                self.rfile.readline()
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _reply(self):
        body = self._body()
        out = json.dumps({
            "argv": sys.argv[1:],
            "method": self.command,
            "path": self.path,
            "host": self.headers.get("Host"),
            "authorization": self.headers.get("Authorization"),
            "env_names": sorted(os.environ),
            "body_length": len(body),
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_POST = do_DELETE = _reply

    def do_GET(self):
        if self.path != "/sse":
            return self._reply()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self.wfile.write(b"data: first\n\n")
            self.wfile.flush()
            time.sleep(PAUSE)
            self.wfile.write(b"data: second\n\n")
            self.wfile.flush()
        except OSError:
            pass
        self.close_connection = True


if __name__ == "__main__":
    ThreadingHTTPServer((_option("--host", "127.0.0.1"), int(_option("--port", "0"))), Handler).serve_forever()
