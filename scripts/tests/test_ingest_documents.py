#!/usr/bin/env python3
"""Tests for scripts/ingest-documents.py (#26).

Standard library only: requests, qdrant_client and pypdf are replaced by
in-memory stubs, so nothing touches the network, Qdrant or the embedding server.

Usage: python3 scripts/tests/test_ingest_documents.py      (exit 0 = all passed)
"""

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "ingest-documents.py"


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Store:
    """Fake Qdrant: {collection: {point id: point}}."""

    def __init__(self):
        self.data = {}

    def upsert(self, collection_name, points):
        coll = self.data.setdefault(collection_name, {})
        for p in points:
            coll[p.id] = p

    def delete(self, collection_name, points_selector):
        source, index = points_selector.filter.must
        coll = self.data.get(collection_name, {})
        for pid, p in list(coll.items()):
            if (p.payload[source.key] == source.match.value
                    and p.payload[index.key] >= index.range.gte):
                del coll[pid]

    def count(self, collection):
        return len(self.data.get(collection, {}))


def response(body):
    return Obj(raise_for_status=lambda: None, json=lambda: body)


def fake_get(url, timeout):
    return response({})


def fake_post(url, json, timeout):
    return response({"data": [{"embedding": [0.0] * 768}]})


def load(store):
    """Import the script against the stubs."""
    requests = types.ModuleType("requests")
    requests.get, requests.post = fake_get, fake_post
    client = types.ModuleType("qdrant_client")
    client.QdrantClient = lambda url: store
    models = types.ModuleType("qdrant_client.models")
    for name in ("FieldCondition", "Filter", "FilterSelector", "MatchValue",
                 "PointStruct", "Range"):
        setattr(models, name, type(name, (Obj,), {}))
    with mock.patch.dict(sys.modules, {"requests": requests, "qdrant_client": client,
                                       "qdrant_client.models": models}):
        spec = importlib.util.spec_from_file_location("ingest", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def pypdf_stub(*pages):
    module = types.ModuleType("pypdf")
    module.PdfReader = lambda path: Obj(
        pages=[Obj(extract_text=lambda text=text: text) for text in pages])
    return module


class IngestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = Store()
        self.ingest = load(self.store)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text)
        return str(path)

    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                self.ingest.main(list(argv))
                rc = 0
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue()

    def test_file_counts_once_and_not_again_on_rerun(self):
        path = self.write("a.md", "hello qdrant")
        self.assertEqual(self.store.count("documents"), 0)
        for _ in range(2):
            rc, out = self.run_main(path, "--collection", "documents")
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.store.count("documents"), 1, out)

    def test_default_collection_and_several_files(self):
        rc, out = self.run_main(self.write("a.md", "one"), self.write("b.md", "one"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.store.count("documents"), 2)

    def test_relative_and_absolute_path_are_the_same_file(self):
        path = self.write("a.md", "one")
        self.run_main(path)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.dir)
        self.run_main("a.md")
        self.assertEqual(self.store.count("documents"), 1)

    def test_shorter_file_drops_its_old_chunks_only(self):
        long = self.write("a.md", "word " * 1000)
        self.run_main(long, self.write("b.md", "other"))
        self.assertEqual(self.store.count("documents"), 4)
        self.write("a.md", "word")
        self.run_main(long)
        self.assertEqual(self.store.count("documents"), 2)

    def test_file_emptied_since_last_run_loses_its_chunks_only(self):
        path = self.write("a.md", "word " * 1000)
        self.run_main(path, self.write("b.md", "other"))
        self.write("a.md", "")
        rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn("earlier chunks of it removed", out)
        self.assertEqual([p.payload["filename"] for p in self.store.data["documents"].values()],
                         ["b.md"])

    def test_pdf_that_lost_its_text_layer_loses_its_chunks(self):
        path = self.write("a.pdf", "%PDF-1.7")
        for pages, count in ((("text",), 1), (("", None), 0)):
            with mock.patch.dict(sys.modules, {"pypdf": pypdf_stub(*pages)}):
                self.run_main(path)
            self.assertEqual(self.store.count("documents"), count)

    def test_read_error_keeps_the_old_chunks(self):
        path = self.write("a.pdf", "%PDF-1.7")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf_stub("text")}):
            self.run_main(path)
        broken = types.ModuleType("pypdf")
        broken.PdfReader = mock.Mock(side_effect=ValueError("corrupt"))
        for module in (broken, None):  # unreadable file; pypdf missing
            with mock.patch.dict(sys.modules, {"pypdf": module}):
                rc, out = self.run_main(path)
            self.assertEqual(rc, 1, out)
            self.assertEqual(self.store.count("documents"), 1, out)

    def test_named_file_not_ingested_exits_1(self):
        for path in (str(self.dir / "missing.md"), self.write("empty.md", "")):
            rc, out = self.run_main(path)
            self.assertEqual(rc, 1, out)
        self.assertEqual(self.store.count("documents"), 0)

    def test_embedding_failure_exits_1(self):
        with mock.patch.object(self.ingest, "get_embedding", lambda text: None):
            rc, out = self.run_main(self.write("a.md", "one"))
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.store.count("documents"), 0)

    def test_qdrant_failure_exits_1(self):
        with mock.patch.object(self.store, "upsert", side_effect=RuntimeError("no such collection")):
            rc, out = self.run_main(self.write("a.md", "one"))
        self.assertEqual(rc, 1, out)
        self.assertIn("no such collection", out)

    def test_collection_without_file_is_a_usage_error(self):
        rc, out = self.run_main("--collection", "documents")
        self.assertEqual(rc, 2, out)

    def test_pdf_text_is_extracted(self):
        path = self.write("a.PDF", "%PDF-1.7 binary junk")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf_stub("page one", "page two")}):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 0, out)
        [point] = self.store.data["documents"].values()
        self.assertEqual(point.payload["text"], "page one page two")

    def test_pdf_without_pypdf_says_how_to_install_it(self):
        path = self.write("a.pdf", "%PDF-1.7 binary junk")
        with mock.patch.dict(sys.modules, {"pypdf": None}):  # import raises
            rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn("pypdf is needed", out)
        self.assertIn("python3 -m venv", out)
        self.assertEqual(self.store.count("documents"), 0)

    def test_directory_mode_continues_past_a_failing_file(self):
        self.write("a.pdf", "%PDF-1.7")
        self.write("b.md", "text")
        with mock.patch.dict(sys.modules, {"pypdf": None}), \
                contextlib.redirect_stdout(io.StringIO()):
            total = self.ingest.ingest_directory(str(self.dir), "research", [".pdf", ".md"])
        self.assertEqual(total, 1)
        self.assertEqual(self.store.count("research"), 1)

    def test_no_arguments_ingests_the_directories(self):
        with mock.patch.object(self.ingest, "ingest_directory", return_value=0) as walk:
            rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertEqual([c.args[1] for c in walk.call_args_list],
                         ["research", "code", "security"])


if __name__ == "__main__":
    unittest.main()
