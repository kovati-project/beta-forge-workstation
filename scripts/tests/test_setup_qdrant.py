#!/usr/bin/env python3
"""Tests for scripts/setup-qdrant.py: its exit statuses, and Qdrant going away on the way.

Standard library only. Qdrant is a small HTTP server on 127.0.0.1 with a free port.

Usage: python3 scripts/tests/test_setup_qdrant.py      (exit 0 = all passed)
"""

import contextlib
import importlib.util
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "setup-qdrant.py"
spec = importlib.util.spec_from_file_location("setup_qdrant", SCRIPT)
setup_qdrant = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_qdrant)

NAMES = [name for name, _ in setup_qdrant.COLLECTIONS]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, status, body, length=None):
        self.send_response(status)
        self.send_header("Content-Length", str(length or len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        qdrant = self.server.qdrant
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        call = f"{self.command} {self.path}"
        qdrant.calls.append(call)
        trouble = qdrant.trouble.get(call)
        name = self.path.rpartition("/")[2]
        if trouble == "drop":
            self.close_connection = True
        elif trouble == "cut":
            self.answer(200, b"{", length=100)
            self.close_connection = True
        elif isinstance(trouble, bytes):
            self.answer(200, trouble)
        elif trouble:
            self.answer(trouble, b"no")
        elif self.path == "/collections":
            self.answer(200, b"{}")
        elif self.command == "PUT":
            qdrant.sizes[name] = 768
            self.answer(200, b"{}")
        elif name in qdrant.sizes:
            self.answer(200, json.dumps({"result": {"points_count": 5, "config": {"params": {
                "vectors": {"size": qdrant.sizes[name]}}}}}).encode())
        else:
            self.answer(404, b"{}")

    do_GET = do_PUT = handle_request


class SetupQdrant(unittest.TestCase):
    def setUp(self):
        self.sizes = {}     # collection -> vector size
        self.trouble = {}   # "GET /collections/x" -> "drop", "cut", an answer (bytes) or a status
        self.calls = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.qdrant = self
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def run_script(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict("os.environ", {"no_proxy": "*"}):
            rc = setup_qdrant.main(["--url", self.url, "--wait", "0", *args])
        return rc, out.getvalue(), err.getvalue()

    def test_creates_what_is_missing(self):
        self.sizes["code"] = 768
        rc, out, err = self.run_script()
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(sorted(self.sizes), sorted(NAMES))
        self.assertNotIn("PUT /collections/code", self.calls)

    def test_check_changes_nothing(self):
        rc, out, _ = self.run_script("--check")
        self.assertEqual(rc, 1)
        self.assertEqual(out.count("MISSING"), len(NAMES))
        self.assertFalse([c for c in self.calls if c.startswith("PUT")])

    def test_another_vector_size_is_status_1(self):
        self.sizes = dict.fromkeys(NAMES, 768) | {"code": 384}
        rc, out, _ = self.run_script()
        self.assertEqual(rc, 1)
        self.assertIn("MISMATCH code: vector size 384", out)

    def test_an_error_answer_is_status_1_and_the_rest_goes_on(self):
        self.trouble["GET /collections/code"] = 500
        rc, out, _ = self.run_script()
        self.assertEqual(rc, 1)
        self.assertIn("FAILED   code: GET returned 500", out)
        self.assertIn("security", self.sizes)

    def test_not_there_from_the_start_is_status_3(self):
        for trouble, reason in (("drop", "closed connection"), ("cut", "IncompleteRead"), (503, "HTTP 503"),
                                (b"<html>", "not JSON"), (b"", "not a JSON object"), (b"[1]", "not a JSON object")):
            with self.subTest(trouble):
                self.trouble["GET /collections"] = trouble
                rc, _, err = self.run_script()
                self.assertEqual(rc, 3)
                self.assertIn("not reachable", err)
                self.assertIn(reason, err)

    def test_an_unusable_url_is_a_usage_error_without_waiting(self):
        for url in ("http://127.0.0.1:abc", "http://a b/", "http://[::1", "localhost:6333", ""):
            with self.subTest(url), mock.patch.object(setup_qdrant, "wait_for_qdrant") as wait:
                with self.assertRaises(SystemExit) as stop:
                    self.run_script("--url", url)
                self.assertEqual(stop.exception.code, 2)
                wait.assert_not_called()

    def test_help_lists_the_exit_statuses(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            setup_qdrant.main(["--help"])
        self.assertIn("3 Qdrant unreachable", out.getvalue())

    def test_going_away_on_the_way_is_status_3(self):
        for call in ("GET /collections/code", "PUT /collections/code"):
            for trouble in ("drop", "cut", b"<html>", b"", b"[1]"):
                with self.subTest(call=call, trouble=trouble):
                    self.sizes, self.calls = {}, []
                    self.trouble = {call: trouble}
                    rc, out, err = self.run_script()
                    self.assertEqual(rc, 3)
                    self.assertIn("created  documents", out)
                    self.assertIn("stopped answering", err)
                    self.assertNotIn("OK", out)
                    self.assertEqual(self.calls[-1], call)      # and stops there

    def test_a_timeout_on_the_way_is_status_3(self):
        real = setup_qdrant.urllib.request.urlopen

        def urlopen(req, timeout):
            if req.full_url.endswith("/code"):
                raise TimeoutError("timed out")
            return real(req, timeout=timeout)
        with mock.patch.object(setup_qdrant.urllib.request, "urlopen", urlopen):
            rc, _, err = self.run_script()
        self.assertEqual(rc, 3)
        self.assertIn("timed out", err)


if __name__ == "__main__":
    unittest.main()
