#!/usr/bin/env python3
"""Tests for scripts/setup-qdrant.py: its exit statuses, which existing collections it
accepts, and Qdrant going away on the way.

Standard library only. Qdrant is a small HTTP server on 127.0.0.1 with a free port,
whose answers have the shapes of Qdrant 1.20.2.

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
        if isinstance(trouble, list):       # one per call, then as usual
            trouble = trouble.pop(0) if trouble else None
        name = self.path.rpartition("/")[2]
        if trouble == "drop":
            self.close_connection = True
        elif trouble in ("taken", "taken, then gone"):   # PUT: another run was first
            if trouble == "taken":
                qdrant.sizes.setdefault(name, 768)
            self.answer(409, b'{"status": {"error": "Wrong input: it already exists!"}}')
        elif trouble == "not http":
            self.wfile.write(b"SSH-2.0-OpenSSH\r\n")
            self.close_connection = True
        elif trouble == "cut":
            self.answer(200, b"{", length=100)
            self.close_connection = True
        elif isinstance(trouble, bytes):
            self.answer(200, trouble)
        elif trouble:
            self.answer(trouble, b"no")
        elif self.path == "/collections":
            self.answer(200, b'{"result": {"collections": []}, "status": "ok"}')
        elif self.command == "PUT":
            qdrant.sizes[name] = 768
            self.answer(200, b'{"result": true, "status": "ok"}')
        elif name in qdrant.sizes or name in qdrant.params:
            params = qdrant.params.get(name) or {
                "vectors": {"size": qdrant.sizes.get(name), "distance": "Cosine"}}
            self.answer(200, json.dumps({"result": {"points_count": 5, "config": {
                "params": params}}}).encode())
        else:
            self.answer(404, b'{"status": {"error": "Not found"}}')

    do_GET = do_PUT = handle_request


class SetupQdrant(unittest.TestCase):
    def setUp(self):
        self.sizes = {}     # collection -> vector size
        self.params = {}    # collection -> its config.params, where the size does not say it all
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

    def assert_another_server(self, err):
        self.assertIn("was not Qdrant's", err)
        self.assertIn("check the URL", err)
        self.assertNotIn("stopped answering", err)
        self.assertNotIn("docker logs", err)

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

    def test_a_collection_ingest_cannot_write_to_is_status_1_and_left_alone(self):
        vector = {"size": 768, "distance": "Cosine"}
        named = "named vectors ({}), expected one unnamed vector"
        for params, said in (
                ({"vectors": {"text": vector}}, named.format("'text'")),
                ({"vectors": {"size": vector}}, named.format("'size'")),
                ({"vectors": {"b": vector, "": vector}}, named.format("'', 'b'")),
                ({"vectors": {}, "sparse_vectors": {"s": {}}}, "no dense vector"),
                ({"sparse_vectors": {"s": {}}}, "no dense vector"),
                ({"vectors": dict(vector, distance="Dot")}, "distance Dot, expected Cosine"),
                ({"vectors": dict(vector, datatype="uint8")},
                 "datatype uint8, expected float32 or float16"),
                ({"vectors": {"size": 384, "distance": "Euclid"}},
                 "vector size 384, expected 768; distance Euclid, expected Cosine")):
            for args in ((), ("--check",)):
                with self.subTest(params=params, args=args):
                    self.sizes, self.calls = dict.fromkeys(NAMES, 768), []
                    self.params = {"code": params}
                    rc, out, err = self.run_script(*args)
                    self.assertEqual((rc, err), (1, ""), out)
                    self.assertIn(f"  MISMATCH code: {said}", out)
                    self.assertNotIn("ok       code", out)
                    self.assertNotIn("Qdrant collections: OK", out)
                    self.assertIn("ok       security", out)
                    self.assertTrue(all(c.startswith("GET ") for c in self.calls), self.calls)

    def test_a_collection_ingest_can_write_to_is_ok(self):
        vector = {"size": 768, "distance": "Cosine"}
        for params in ({"vectors": dict(vector, datatype="float32")},
                       {"vectors": dict(vector, datatype="float16")},
                       {"vectors": dict(vector, on_disk=True)},
                       {"vectors": {"": vector}},     # the unnamed vector, spelled out
                       {"vectors": vector, "sparse_vectors": {"s": {}}}):
            with self.subTest(params=params):
                self.sizes, self.params = dict.fromkeys(NAMES, 768), {"code": params}
                rc, out, err = self.run_script()
                self.assertEqual((rc, err), (0, ""), out)
                self.assertIn("ok       code (5 points)", out)

    def test_an_unnamed_vector_that_is_not_an_object_is_a_mismatch(self):
        # {"": 768} is not a vector's config: said as such, not a traceback
        self.sizes, self.params = dict.fromkeys(NAMES, 768), {"code": {"vectors": {"": 768}}}
        rc, out, err = self.run_script()
        self.assertEqual((rc, err), (1, ""), out)
        self.assertIn("  MISMATCH code: named vectors (''), expected one unnamed vector", out)
        self.assertIn("ok       security", out)

    def test_a_collection_another_run_created_meanwhile_is_not_a_failure(self):
        self.trouble["PUT /collections/code"] = "taken"
        rc, out, err = self.run_script()
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("ok       code (5 points)", out)
        self.assertIn("Qdrant collections: OK", out)

    def test_a_collection_another_run_created_meanwhile_is_judged_like_any_other(self):
        self.trouble["PUT /collections/code"] = "taken"
        self.sizes["code"] = 384                       # what is there after the 409 ...
        self.trouble["GET /collections/code"] = [404]  # ... and was not there before the PUT
        rc, out, _ = self.run_script()
        self.assertEqual(rc, 1, out)
        self.assertIn("MISMATCH code: vector size 384", out)

    def test_a_collection_that_is_still_being_created_is_read_again(self):
        # Qdrant answers 500 while the other run's create is not finished: before
        # this run's own create is refused, and after it
        for trouble, taken in (([500, 500], False), ([404, 500, 500], True)):
            with self.subTest(trouble=trouble):
                self.sizes, self.calls = ({} if taken else {"code": 768}), []
                self.trouble = {"GET /collections/code": list(trouble)}
                if taken:
                    self.trouble["PUT /collections/code"] = "taken"
                rc, out, err = self.run_script()
                self.assertEqual((rc, err), (0, ""), out)
                self.assertIn("ok       code (5 points)", out)
                self.assertEqual(self.calls.count("GET /collections/code"), len(trouble) + 1)

    def test_a_refused_create_is_status_1(self):
        for trouble, said in ((400, "FAILED   code: PUT returned 400"),
                              ("taken, then gone", "FAILED   code: GET returned 404")):
            with self.subTest(trouble=trouble):
                self.sizes, self.trouble = {}, {"PUT /collections/code": trouble}
                rc, out, _ = self.run_script()
                self.assertEqual(rc, 1, out)
                self.assertIn(said, out)
                self.assertIn("created  security", out)

    def test_a_failed_read_after_a_409_says_why_the_create_was_refused(self):
        for gets, create, said in (([404], "taken, then gone", "GET returned 404"),
                                   ([404] + [500] * 50, "taken", "GET returned 500")):
            with self.subTest(said=said), mock.patch.object(setup_qdrant, "BUSY_WAIT", 0.3):
                self.sizes = {}
                self.trouble = {"GET /collections/code": list(gets), "PUT /collections/code": create,
                                "GET /collections/research": 403}
                rc, out, _ = self.run_script()
                self.assertEqual(rc, 1, out)
                lines = {line.split()[1]: line for line in out.splitlines() if "FAILED" in line}
                self.assertIn(said, lines["code:"])
                self.assertIn("after PUT returned 409", lines["code:"])
                self.assertIn("Wrong input: it already exists!", lines["code:"])
                self.assertNotIn("409", lines["research:"])     # not carried to the next one

    def test_a_mismatch_says_what_to_do_instead_of_running_again(self):
        doc = SCRIPT.parents[1] / "plan/deployment/phase09-storage-rag.md"
        self.assertIn("\n## Recreating a collection\n", doc.read_text(encoding="utf-8"))
        for args, others_missing in (((), False), (("--check",), False), (("--check",), True)):
            with self.subTest(args=args, others_missing=others_missing):
                self.sizes = {"code": 384}
                if not others_missing:
                    self.sizes = dict.fromkeys(NAMES, 768) | self.sizes
                rc, out, _ = self.run_script(*args)
                self.assertEqual(rc, 1, out)
                self.assertIn("running this again does not change a MISMATCH", out)
                self.assertIn("recreated and its documents ingested again; this deletes what is in it", out)
                self.assertIn('plan/deployment/phase09-storage-rag.md, "Recreating a collection"', out)
                self.assertEqual("run without --check to create" in out, others_missing)

    def test_without_a_mismatch_nothing_is_to_be_recreated(self):
        rc, out, _ = self.run_script("--check")          # everything missing
        self.assertEqual(rc, 1)
        self.assertIn("Qdrant collections: missing (run without --check to create)", out)
        self.assertNotIn("recreated", out)
        self.sizes = dict.fromkeys(NAMES, 768)
        self.trouble["GET /collections/code"] = 403      # one cannot be read
        for args in ((), ("--check",)):
            with self.subTest(args=args):
                rc, out, _ = self.run_script(*args)
                self.assertEqual(rc, 1, out)
                self.assertNotIn("run without --check", out)
                self.assertNotIn("recreated", out)

    def test_an_answer_that_is_not_qdrants_from_the_start_is_status_3(self):
        for answer in (b"{}", b'{"data": []}', b'{"result": []}', b'{"result": {"collections": {}}}'):
            with self.subTest(answer=answer):
                self.trouble["GET /collections"] = answer
                rc, out, err = self.run_script()
                self.assertEqual(rc, 3)
                self.assertIn("doesn't look like Qdrant", err)
                self.assertIn("check the URL", err)
                self.assertNotIn("Start it with", err)
                self.assertNotIn("ok", out)
                self.assertEqual(set(self.calls), {"GET /collections"})

    def test_an_answer_that_is_not_qdrants_on_the_way_is_status_3(self):
        for call, answer in (
                ("GET /collections/code", b"{}"),
                ("GET /collections/code", b'{"result": null}'),
                ("GET /collections/code", b'{"result": {"points_count": 5}}'),
                ("GET /collections/code", b'{"result": {"config": {"params": []}}}'),
                ("GET /collections/code", b'{"result": {"config": {"params": {"vectors": [768]}}}}'),
                ("PUT /collections/code", b"{}"),
                ("PUT /collections/code", b'{"result": "created"}')):
            with self.subTest(call=call, answer=answer):
                self.sizes, self.calls, self.trouble = {}, [], {call: answer}
                rc, out, err = self.run_script()
                self.assertEqual(rc, 3, out)
                self.assertIn("doesn't look like Qdrant", err)
                self.assert_another_server(err)
                self.assertNotIn(" code", out)
                self.assertNotIn("OK", out)

    def test_an_error_answer_is_status_1_and_the_rest_goes_on(self):
        self.trouble["GET /collections/code"] = 500
        with mock.patch.object(setup_qdrant, "BUSY_WAIT", 0.3):
            rc, out, _ = self.run_script()
        self.assertGreater(self.calls.count("GET /collections/code"), 1)
        self.assertEqual(rc, 1)
        self.assertIn("FAILED   code: GET returned 500", out)
        self.assertIn("security", self.sizes)

    def test_not_there_from_the_start_is_status_3(self):
        # no answer, or a Qdrant in trouble: start it. Another server's answer: check the URL
        start, check = "Start it with:", "check the URL"
        for trouble, reason, advice in (
                ("drop", "closed connection", start), ("cut", "IncompleteRead", start),
                (503, "HTTP 503", start), (b"<html>", "not JSON", check),
                (b"", "not a JSON object", check), (b"[1]", "not a JSON object", check),
                (404, "HTTP 404", check), ("not http", "SSH-2.0", check)):
            with self.subTest(trouble):
                self.trouble["GET /collections"] = trouble
                rc, _, err = self.run_script()
                self.assertEqual(rc, 3)
                self.assertIn("not reachable", err)
                self.assertIn(reason, err)
                self.assertIn(advice, err)
                self.assertNotIn(check if advice == start else start, err)

    def test_a_qdrant_answering_500_from_the_start_is_to_be_started_not_a_wrong_url(self):
        # 500 is the lowest status of a Qdrant in trouble
        self.trouble["GET /collections"] = 500
        rc, _, err = self.run_script()
        self.assertEqual(rc, 3)
        self.assertIn("HTTP 500", err)
        self.assertIn("Start it with:", err)
        self.assertNotIn("check the URL", err)

    def test_a_first_line_that_is_not_http_is_quoted_without_its_line_end(self):
        self.trouble["GET /collections"] = "not http"
        rc, _, err = self.run_script()
        self.assertEqual(rc, 3)
        self.assertNotIn("\r", err)
        self.assertIn("after 0s: SSH-2.0-OpenSSH\n", err)

    def test_no_access_from_the_start_is_status_3_and_names_the_api_key(self):
        for status in (401, 403):
            for args in ((), ("--check",)):
                with self.subTest(status=status, args=args):
                    self.trouble["GET /collections"] = status
                    self.calls = []
                    rc, _, err = self.run_script(*args)
                    self.assertEqual(rc, 3)
                    self.assertIn(f"no access to Qdrant at {self.url}: HTTP {status}", err)
                    self.assertIn("it wants an API key", err)
                    for setting in ("QDRANT__SERVICE__API_KEY", "READ_ONLY_API_KEY", "ALT_API_KEY"):
                        self.assertIn(setting, err)
                    self.assertIn("If it is another server, check the URL", err)
                    self.assertNotIn("not reachable", err)
                    self.assertNotIn("Start it with", err)
                    self.assertEqual(set(self.calls), {"GET /collections"})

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
            for trouble in ("drop", "cut", b"<html>", b"", b"[1]", "not http"):
                with self.subTest(call=call, trouble=trouble):
                    self.sizes, self.calls = {}, []
                    self.trouble = {call: trouble}
                    rc, out, err = self.run_script()
                    self.assertEqual(rc, 3)
                    self.assertIn("created  documents", out)
                    if trouble in ("drop", "cut"):
                        self.assertIn("stopped answering", err)
                        self.assertIn("docker logs qdrant", err)
                        self.assertNotIn("check the URL", err)
                    else:
                        self.assert_another_server(err)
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
