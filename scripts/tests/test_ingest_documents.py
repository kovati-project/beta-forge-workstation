#!/usr/bin/env python3
"""Tests for scripts/ingest-documents.py (#26).

Standard library only: requests, qdrant_client and pypdf are replaced by
in-memory stubs, so nothing touches the network, Qdrant or the embedding server.

Usage: python3 scripts/tests/test_ingest_documents.py      (exit 0 = all passed)
"""

import contextlib
import importlib.util
import io
import itertools
import json
import logging
import multiprocessing
import os
import queue
import random
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import types
import unicodedata
import unittest
import uuid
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
        self.missing = set()  # collections that were never created

    def collection_exists(self, name):
        return name not in self.missing

    def upsert(self, collection_name, points):
        coll = self.data.setdefault(collection_name, {})
        for p in points:
            coll[p.id] = p

    def delete(self, collection_name, points_selector):
        [source] = points_selector.filter.must
        keep = {i for c in points_selector.filter.must_not or [] for i in c.has_id}
        coll = self.data.get(collection_name, {})
        for pid, p in list(coll.items()):
            if p.payload[source.key] == source.match.value and pid not in keep:
                del coll[pid]

    def count(self, collection):
        return len(self.data.get(collection, {}))


def response(body):
    return Obj(raise_for_status=lambda: None, json=lambda: body)


def fake_get(url, timeout):
    return response({})


def fake_post(url, json, timeout):
    return response({"data": [{"embedding": [0.0] * 768}]})


class HTTPError(Exception):
    """requests' HTTPError: it carries the answer."""

    def __init__(self, response):
        super().__init__(f"{response.status_code} Client Error for url: ...")
        self.response = response


def refusal(status, body=None, text=""):
    """An error answer; without a body its json() fails, as on a plain-text page."""
    def json():
        if body is None:
            raise ValueError("not JSON")
        return body

    answer = Obj(status_code=status, text=text, json=json)

    def raise_for_status():
        raise HTTPError(answer)

    answer.raise_for_status = raise_for_status
    return answer


def vllm_error(status, message):
    """The body vLLM v0.23.0 sends with an error."""
    return refusal(status, {"error": {"message": message, "type": "BadRequestError",
                                      "param": None, "code": status}})


def nfd_len(text):
    return len(unicodedata.normalize("NFD", text))


def load(store):
    """Import the script against the stubs."""
    requests = types.ModuleType("requests")
    requests.get, requests.post = fake_get, fake_post
    client = types.ModuleType("qdrant_client")
    client.QdrantClient = lambda url, timeout: store
    models = types.ModuleType("qdrant_client.models")
    for name in ("FieldCondition", "Filter", "FilterSelector", "HasIdCondition",
                 "MatchValue", "PointStruct"):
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


class Hung(BaseException):
    pass


def end_process(pid):
    """Kill a process that should have ended already."""
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)


def alive(pid):
    """Whether the process runs; one that has ended but not been waited for does not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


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
        down = mock.Mock(side_effect=self.ingest.EmbedError("down"))
        with mock.patch.object(self.ingest, "get_embedding", down):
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

    def run_directories(self, *names):
        """A run without arguments, on directories of these names under self.dir."""
        patterns = [(str(self.dir / name), name, [".pdf", ".md", ".js"]) for name in names]
        with mock.patch.object(self.ingest, "DIRECTORIES", patterns):
            return self.run_main()

    def test_directory_mode_continues_past_a_failing_file_and_exits_1(self):
        (self.dir / "research").mkdir()
        (self.dir / "code").mkdir()
        self.write("research/a.pdf", "%PDF-1.7")
        self.write("research/b.md", "text")
        self.write("code/c.md", "text")
        with mock.patch.dict(sys.modules, {"pypdf": None}):
            rc, out = self.run_directories("research", "code")
        self.assertEqual(rc, 1, out)
        self.assertIn("1 file(s) or folder(s) not ingested", out)
        self.assertEqual(self.store.count("research"), 1)
        self.assertEqual(self.store.count("code"), 1)

    def test_directory_mode_embedding_and_qdrant_failures_exit_1(self):
        (self.dir / "research").mkdir()
        self.write("research/a.md", "one")
        down = mock.Mock(side_effect=self.ingest.EmbedError("down"))
        for patch in (mock.patch.object(self.ingest, "get_embedding", down),
                      mock.patch.object(self.store, "upsert", side_effect=RuntimeError("down"))):
            with patch:
                rc, out = self.run_directories("research")
            self.assertEqual(rc, 1, out)

    def test_nothing_to_ingest_is_ok(self):
        for name in ("research", "code"):
            (self.dir / name).mkdir()
        rc, out = self.run_directories("research", "code")  # a fresh install
        self.assertEqual(rc, 0, out)
        self.write("code/__init__.md", "")  # no text: skipped, not failed
        rc, out = self.run_directories("research", "code")
        self.assertEqual(rc, 0, out)

    def test_one_missing_directory_is_skipped(self):
        (self.dir / "research").mkdir()
        self.write("research/a.md", "one")
        rc, out = self.run_directories("research", "security")
        self.assertEqual(rc, 0, out)
        self.assertIn("SKIP directory not found", out)
        self.assertEqual(self.store.count("research"), 1)

    def test_no_directory_at_all_exits_1(self):
        rc, out = self.run_directories("research", "code")
        self.assertEqual(rc, 1, out)
        self.assertIn("none of these directories exists", out)

    def test_file_where_a_directory_belongs_exits_1(self):
        self.write("research", "not a directory")
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 1, out)
        self.assertIn("not a directory", out)

    def test_folder_named_like_a_source_file_is_not_a_failure(self):
        (self.dir / "code" / "chart.js").mkdir(parents=True)
        self.write("code/chart.js/index.js", "one")
        rc, out = self.run_directories("code")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.store.count("code"), 1)

    def test_extension_in_capitals_is_ingested_and_others_are_not(self):
        (self.dir / "research" / "sub").mkdir(parents=True)
        self.write("research/REPORT.PDF", "")
        self.write("research/sub/Notes.Md", "one")
        self.write("research/plain.md", "two")
        self.write("research/photo.JPG", "three")
        self.write("research/README", "four")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf_stub("page one")}):
            rc, out = self.run_directories("research")
        self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(p.payload["filename"] for p in self.store.data["research"].values()),
                         ["Notes.Md", "REPORT.PDF", "plain.md"])

    @unittest.skipIf(os.geteuid() == 0, "root lists every directory")
    def test_folder_that_cannot_be_listed_exits_1(self):
        locked = self.dir / "research" / "locked"
        locked.mkdir(parents=True)
        self.write("research/a.md", "one")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 1, out)
        self.assertIn(str(locked), out)
        self.assertEqual(self.store.count("research"), 1)

    @unittest.skipIf(os.geteuid() == 0, "root enters every directory")
    def test_folder_that_can_be_listed_but_not_entered_fails_its_files(self):
        locked = self.dir / "research" / "locked"
        locked.mkdir(parents=True)
        (self.dir / "code").mkdir()
        self.write("research/locked/b.md", "one")
        self.write("research/z.md", "two")
        self.write("code/c.md", "three")
        locked.chmod(0o644)
        self.addCleanup(locked.chmod, 0o700)
        rc, out = self.run_directories("research", "code")
        self.assertEqual(rc, 1, out)
        self.assertIn(str(locked / "b.md"), out)
        self.assertIn("1 file(s) or folder(s) not ingested", out)
        self.assertEqual(self.store.count("research"), 1)
        self.assertEqual(self.store.count("code"), 1)

    def test_symlink_to_itself_fails_that_file_only(self):
        (self.dir / "research").mkdir()
        (self.dir / "research" / "a.md").symlink_to("a.md")
        self.write("research/z.md", "two")
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 1, out)
        self.assertIn("a.md", out)
        self.assertIn("1 file(s) or folder(s) not ingested", out)
        self.assertEqual(self.store.count("research"), 1)

    def test_no_arguments_ingests_the_three_directories(self):
        self.assertEqual([(d, c) for d, c, _ in self.ingest.DIRECTORIES],
                         [(f"/data/documents/{c}", c) for c in ("research", "code", "security")])

    def test_next_steps_do_not_ask_to_configure_open_webui(self):
        (self.dir / "research").mkdir()
        rc, out = self.run_directories("research")
        self.assertIn("needs no Qdrant setting", out)
        self.assertIn("http://qdrant:6333", out)
        compose = SCRIPT.parents[1] / "docker" / "compose.webui.yml"
        self.assertIn("QDRANT_URI=http://qdrant:6333", compose.read_text())

    def points(self, collection="documents"):
        return sorted(self.store.data[collection].values(), key=lambda p: p.payload["chunk_index"])

    def test_ordinary_text_is_chunked_by_words_as_before(self):
        text = "".join(f"word{i}\n" if i % 9 else f"Donaudampfschiff{i}. " for i in range(1500))
        words = text.split()
        self.assertEqual(self.ingest.chunk_text(text),
                         [" ".join(words[i:i + 512]) for i in range(0, len(words), 448)])

    def test_chunk_at_the_limit_is_not_cut(self):
        word = "x" * self.ingest.MAX_CHUNK_CHARS
        self.assertEqual(self.ingest.chunk_text(word), [word])
        self.assertEqual(len(self.ingest.chunk_text(word + "x")), 2)

    def test_long_word_is_cut_into_overlapping_pieces_without_loss(self):
        word = "".join(f"{i:06d}" for i in range(5000))  # 30000 characters, no space
        pieces = self.ingest.chunk_text(word)
        overlap = self.ingest.CHAR_OVERLAP
        self.assertGreater(overlap, 0)
        self.assertTrue(all(len(p) <= self.ingest.MAX_CHUNK_CHARS for p in pieces))
        self.assertEqual(pieces[0] + "".join(p[overlap:] for p in pieces[1:]), word)

    def test_long_chunk_of_words_is_cut_between_words(self):
        words = [f"{i:04d}" + "y" * 36 for i in range(512)]  # about 21000 characters
        pieces = self.ingest.cap_chunk(" ".join(words))
        self.assertTrue(all(len(p) <= self.ingest.MAX_CHUNK_CHARS for p in pieces))
        split = [p.split(" ") for p in pieces]
        self.assertTrue(all(set(piece) <= set(words) for piece in split))  # whole words
        self.assertEqual(sorted(set(sum(split, []))), words)  # all of them
        for before, after in zip(split, split[1:]):
            shared = before[before.index(after[0]):]
            self.assertEqual(shared, after[:len(shared)])
            self.assertGreater(len(" ".join(shared)), self.ingest.CHAR_OVERLAP - 50)

    def test_short_words_before_a_long_one_do_not_become_a_short_piece(self):
        pieces = self.ingest.chunk_text("a b " + "x" * 20000)
        self.assertEqual(len(pieces[0]), self.ingest.MAX_CHUNK_CHARS)

    def test_limit_counts_characters_as_the_tokenizer_sees_them(self):
        text = "\ud55c" * 6000  # one Korean syllable, three characters in NFD
        pieces = self.ingest.chunk_text(text)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(nfd_len(p) <= self.ingest.MAX_CHUNK_CHARS for p in pieces))
        self.assertTrue(all(p in text for p in pieces))
        self.assertGreaterEqual(sum(map(len, pieces)), len(text))

    def test_limit_fits_the_model_length_in_compose(self):
        compose = (SCRIPT.parents[1] / "docker" / "compose.inference.yml").read_text()
        service = compose.split("\n  vllm-embed:\n")[1].split("\n    profiles:")[0]
        max_len = int(re.search(r"--max-model-len (\d+)", service).group(1))
        self.assertLessEqual(self.ingest.MAX_CHUNK_CHARS + 2, max_len)  # [CLS] and [SEP]

    def test_cut_chunks_are_replaced_and_removed_like_any_other(self):
        path = self.write("a.js", "x" * 30000)
        for _ in range(2):
            rc, out = self.run_main(path)
            self.assertEqual(rc, 0, out)
            points = self.points()
            self.assertEqual([p.payload["chunk_index"] for p in points], [0, 1, 2, 3, 4], out)
            self.assertEqual({p.payload["total_chunks"] for p in points}, {5})
        self.write("a.js", "x")
        self.run_main(path)
        self.assertEqual(self.store.count("documents"), 1)

    def test_html_keeps_the_visible_text_only(self):
        page = """<!DOCTYPE html><html><head><title>Title</title>
<style>p { color: red }</style><script>var a = "</p><p>no";</script></head>
<body><h1>Head</h1><p>one</p><p>two<br>three</p><ul><li>four</li><li>five</li></ul>
<div>wor<b>ld</b> <a href="data:image/png;base64,AAAA">link</a></div><!-- comment -->
<template><p>hidden</p><template>deeper</template>still hidden</template>
<table><tr><td>six</td><td>seven</td></tr></table>Fish&nbsp;&amp;&nbsp;chips &lt;3 &#x41;
<img src="data:image/png;base64,BBBB" alt="alt"><SCRIPT type="x">no</SCRIPT>end</body></html>"""
        for name in ("a.html", "b.HTM", "c.xhtml"):
            self.assertEqual(self.ingest.read_text(Path(self.write(name, page))).split(),
                             "Title Head one two three four five world link six seven "
                             "Fish & chips <3 A end".split(), name)

    def test_html_block_ends_and_starts_both_separate(self):
        for page in ("one<p>two", "one</p>two"):
            self.assertEqual(self.ingest.html_text(page).split(), ["one", "two"], page)

    def test_broken_html(self):
        for page, words in (
            ("\ufeff<p>one <b>two</p> three", ["one", "two", "three"]),
            ("</template></script>one", ["one"]),
            ("one<script>never closed", ["one"]),
            ("one <!-- never closed", ["one"]),
            ("1 < 2 & 3", ["1", "<", "2", "&", "3"]),
            ("one <p", ["one"]),
            ("<p>Q&A", ["Q&A"]),  # held back until the parser is closed
        ):
            self.assertEqual(self.ingest.html_text(page).split(), words, page)

    def test_html_without_visible_text_loses_its_old_chunks(self):
        path = self.write("a.html", "<p>one</p>")
        self.run_main(path)
        self.write("a.html", "<script>render()</script>")
        rc, out = self.run_main(path)
        self.assertEqual(self.store.count("documents"), 0, out)
        self.assertIn("SKIP no text", out)

    def test_base64_data_uri_is_cut_out_of_markdown_only(self):
        image = "data:image/png;base64," + "iVBOR+/w" * 100 + "=="
        short = "data:image/png;base64," + "A" * 100
        text = f"before ![x]({image}) after ![y]({short})\n[i]: <{image}>"
        self.assertEqual(
            self.ingest.read_text(Path(self.write("a.md", text))),
            f"before ![x](data:image/png;base64,) after ![y]({short})\n"
            "[i]: <data:image/png;base64,>")
        self.assertEqual(self.ingest.read_text(Path(self.write("a.txt", text))), text)

    def run_refused(self, *answers):
        """A run on a file of len(answers) chunks, the server answering them in turn."""
        path = self.write("a.md", "word " * (448 * (len(answers) - 1) + 1))
        with mock.patch.object(self.ingest.requests, "post", mock.Mock(side_effect=answers)):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        return path, out

    def test_refusal_shows_the_server_message_and_the_file(self):
        path, out = self.run_refused(vllm_error(400, "maximum context\nlength is 8192 tokens"))
        self.assertIn(f"ERROR embedding {path}, chunk 1 of 1: "
                      "HTTP 400: maximum context length is 8192 tokens\n", out)
        self.assertIn("running again will not help", out)
        self.assertNotIn("run again", out)

    def test_failure_that_may_pass_says_run_again(self):
        for answer in (vllm_error(500, "boom"), vllm_error(429, "busy"), vllm_error(408, "slow"), vllm_error(404, "no such model"),
                       ConnectionError("connection refused")):
            _, out = self.run_refused(answer)
            self.assertIn("run again", out, answer)
            self.assertNotIn("will not help", out)
        self.assertIn("connection refused", out)

    def test_refused_and_failed_chunks_together_say_run_again(self):
        _, out = self.run_refused(vllm_error(400, "too long"), vllm_error(503, "down"))
        self.assertIn("run again", out)
        self.assertNotIn("will not help", out)

    def test_refusal_of_some_chunks_stores_the_others(self):
        _, out = self.run_refused(vllm_error(400, "too long"), fake_post("", None, 0))
        self.assertIn("only 1 of 2 chunks embedded", out)
        self.assertIn("will not help", out)
        self.assertEqual(self.store.count("documents"), 1)

    def test_long_or_unusual_error_answer_is_one_short_line(self):
        for answer in (refusal(404, text="<html>\n\x1b[31m" + "z" * 1000),
                       refusal(400, {"error": "plain string"}, text="plain string")):
            _, out = self.run_refused(answer)
            [line] = [l for l in out.splitlines() if "ERROR embedding" in l]
            self.assertIn(f"HTTP {answer.status_code}: ", line)
            self.assertIn(answer.text[-6:], line + "...")
            self.assertNotIn("\x1b", out)
            self.assertLess(len(line.split(f"HTTP {answer.status_code}: ")[1]), 301)

    def test_error_body_of_older_vllm(self):
        _, out = self.run_refused(refusal(400, {"object": "error", "message": "too long"}))
        self.assertIn("HTTP 400: too long\n", out)

    # One bad file or name

    def texts(self, collection="documents"):
        return sorted(p.payload["text"] for p in self.store.data.get(collection, {}).values())

    def write_bytes(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return str(path)

    def no_hang(self, seconds=20):
        """Fail, instead of waiting for ever, if a read blocks."""
        def stop(*_):
            raise Hung("the run hung")  # not an Exception: the script must not catch it

        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, stop))
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        signal.setitimer(signal.ITIMER_REAL, seconds, 1)  # again, if it blocks again

    def test_unexpected_error_fails_that_file_only_and_names_it(self):
        real = self.ingest.point_id

        def point_id(source, chunk_index):
            if source.endswith("a.md"):
                raise MemoryError
            return real(source, chunk_index)

        bad, good = self.write("a.md", "big"), self.write("b.md", "fine")
        with mock.patch.object(self.ingest, "point_id", point_id):
            rc, out = self.run_main(bad, good)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"ERROR {bad}: MemoryError", out)
        self.assertEqual(self.texts(), ["fine"])

    def test_answer_without_a_vector_fails_the_file_not_the_run(self):
        for vector in (None, [], "text"):
            answers = [response({"data": [{"embedding": vector}]}), fake_post("", None, 0)]
            with mock.patch.object(self.ingest.requests, "post", mock.Mock(side_effect=answers)):
                rc, out = self.run_main(self.write("a.md", "one"), self.write("b.md", "two"))
            self.assertEqual(rc, 1, out)
            self.assertIn("holds no embedding", out)
            self.assertIn("b.md: 1 chunks", out)

    def test_invalid_unicode_in_pdf_text_is_replaced_not_fatal(self):
        path = self.write("a.pdf", "%PDF-1.7")
        pages = pypdf_stub("lone \ud800 half, pair \ud83d\ude00")
        with mock.patch.dict(sys.modules, {"pypdf": pages}):
            rc, out = self.run_main(path, self.write("b.md", "other"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.texts(), ["lone \ufffd half, pair \U0001f600", "other"])
        self.assertIn(f"NOTE {path}", out)

    def test_name_that_is_not_utf8_fails_that_file_only(self):
        (self.dir / "research").mkdir()
        self.write(os.fsdecode(b"research/caf\xe9.md"), "one")
        self.write("research/z.md", "two")
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 1, out)
        self.assertIn("caf\\udce9.md: the path is not valid UTF-8", out)
        self.assertIn("1 file(s) or folder(s) not ingested", out)
        self.assertEqual(self.texts("research"), ["two"])
        out.encode()  # nothing in it that a terminal could not be sent

    def test_names_cannot_change_the_output_but_stay_readable(self):
        readable = "Gr\u00fc\u00dfe \U0001f468\u200d\U0001f469 10\u202fAM.md"
        odd = "a\n  \u2713 odd name.md: 99 chunks\x1b[2J\u202e.md"
        rc, out = self.run_main(self.write(readable, "one"), self.write(odd, "two"),
                                str(self.dir / "gone\r.md"))
        self.assertIn(f"\u2713 {readable}: 1 chunks\n", out)
        self.assertIn("a\\n  \u2713 odd name.md: 99 chunks\\x1b[2J\\u202e.md: 1 chunks\n", out)
        self.assertIn("gone\\r.md", out)
        self.assertFalse(set("\x1b\r\u202e") & set(out), repr(out))
        self.assertNotIn("\n  \u2713 odd name", out)

    def test_output_in_an_encoding_without_the_name(self):
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="ascii")
        path = self.write("\u00fc.md", "one")
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as done:
            self.ingest.main([path])
        out.flush()
        self.assertEqual(done.exception.code, 0)
        self.assertIn(b"\\xfc.md: 1 chunks", raw.getvalue())

    def test_point_ids_of_ordinary_paths_are_unchanged(self):
        names = ["a.md", "Gr\u00fc\u00dfe \u00e9 \U0001f600.md"]
        self.run_main(*[self.write(name, "one") for name in names])
        self.assertEqual(
            sorted(self.store.data["documents"]),
            sorted(str(uuid.uuid5(uuid.NAMESPACE_URL, f"{(self.dir / name).resolve()}#0"))
                   for name in names))

    # What a directory run reads

    def folder_with_outside(self):
        (self.dir / "research" / "sub").mkdir(parents=True)
        (self.dir / "outside").mkdir()
        self.write("outside/other.md", "elsewhere")
        self.write("research/sub/real.md", "real")
        return self.dir / "research"

    def test_links_out_of_the_folder_are_not_read(self):
        research = self.folder_with_outside()
        (research / "file.md").symlink_to(self.dir / "outside" / "other.md")
        (research / "relative.md").symlink_to("../outside/other.md")
        (research / "device.md").symlink_to(os.devnull)
        (research / "within.md").symlink_to("sub/real.md")
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 0, out)
        self.assertEqual(set(self.texts("research")), {"real"})
        for name in ("file.md", "relative.md", "device.md"):
            self.assertIn(f"SKIP link that leads outside the folder: {research / name}\n", out)

    def test_linked_subfolders_are_named_and_not_followed(self):
        research = self.folder_with_outside()
        (research / "away").symlink_to(self.dir / "outside")
        (research / "again").symlink_to("sub")
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.texts("research"), ["real"])
        for name in ("away", "again"):
            self.assertIn(f"SKIP linked folder, not followed: {research / name}\n", out)

    def test_the_given_folder_may_be_a_link(self):
        self.folder_with_outside()
        (self.dir / "link").symlink_to("research")
        rc, out = self.run_directories("link")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.texts("link"), ["real"])
        self.assertNotIn("SKIP", out)

    def test_pipes_are_skipped_without_waiting(self):
        research = self.folder_with_outside()
        os.mkfifo(research / "pipe.md")
        (research / "to-pipe.md").symlink_to("pipe.md")
        os.mkfifo(research / "pipe.bin")  # not an extension that is read: not mentioned
        self.no_hang()
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.texts("research"), ["real"])
        for name in ("pipe.md", "to-pipe.md"):
            self.assertIn(f"SKIP not a regular file (pipe, socket or device): {research / name}\n",
                          out)
        self.assertNotIn("pipe.bin", out)

    def test_named_pipe_is_refused_without_waiting(self):
        os.mkfifo(self.dir / "pipe.md")
        self.no_hang()
        rc, out = self.run_main(str(self.dir / "pipe.md"))
        self.assertEqual(rc, 1, out)
        self.assertIn("pipe.md: not a regular file", out)

    def test_named_link_may_lead_anywhere(self):
        self.folder_with_outside()
        (self.dir / "research" / "link.md").symlink_to(self.dir / "outside" / "other.md")
        rc, out = self.run_main(str(self.dir / "research" / "link.md"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.texts(), ["elsewhere"])

    def test_file_changed_after_it_was_checked(self):
        research = self.folder_with_outside()
        entry = research / "x.md"
        check = self.ingest.skip_reason
        for change, message in (
            (lambda: os.mkfifo(entry), "x.md: not a regular file"),
            (lambda: entry.symlink_to(self.dir / "outside" / "other.md"), "x.md: leads outside"),
        ):
            self.write("research/x.md", "was text")

            def swap(filepath, root, change=change):
                why = check(filepath, root)
                if filepath == entry:
                    entry.unlink()
                    change()
                return why

            self.no_hang()
            with mock.patch.object(self.ingest, "skip_reason", swap):
                rc, out = self.run_directories("research")
            self.assertEqual(rc, 1, out)
            self.assertIn(message, out)
            self.assertEqual(self.texts("research"), ["real"])
            entry.unlink()

    # Text decoding

    def test_utf8_bom_and_utf16_with_bom_are_read(self):
        text = "Gr\u00fc\u00dfe \U0001f600"
        for name, data in (("a.md", b"\xef\xbb\xbf" + text.encode()),
                           ("b.txt", b"\xff\xfe" + text.encode("utf-16-le")),
                           ("c.py", b"\xfe\xff" + text.encode("utf-16-be")),
                           ("d.html", text.encode("utf-16"))):
            self.assertEqual(self.ingest.read_text(Path(self.write_bytes(name, data))), text, name)

    def test_text_that_cannot_be_decoded_keeps_the_earlier_chunks(self):
        russian = "\u041f\u0440\u0438\u0432\u0435\u0442, 7."
        docx = b"PK\x03\x04\x14\x00\x06\x00word/document.xml" + bytes(range(256))
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        for name, data, message in (
            ("ru.txt", russian.encode("cp1251"), "not UTF-8 text (byte 0); convert it"),
            ("de.md", "M\u00fcller".encode("latin-1"), "e.g. with iconv"),
            ("one-bad-byte.py", b"# fine\n# \xff\nx = 1\n", "not UTF-8 text (byte 9)"),
            ("wide.txt", "text".encode("utf-16-le"), "binary file, or UTF-16 without"),
            ("cut.txt", b"\xff\xfea", "not utf-16 text"),
            ("utf32.txt", b"\xff\xfe\x00\x00t\x00\x00\x00", "binary file"),  # a UTF-16 BOM too
            ("zeros.txt", bytes(3000), "binary file"),
            ("report.docx", docx, "binary file"),
            ("image.png", png, "binary file"),
            ("photo.jpg", b"\xff\xd8\xff\xe0 no NUL here", "not UTF-8 text"),
        ):
            path = self.write(name, "earlier")
            self.run_main(path, "--collection", name)
            self.write_bytes(name, data)
            rc, out = self.run_main(path, "--collection", name)
            self.assertEqual(rc, 1, out)
            self.assertIn(f"ERROR {path}: ", out)
            self.assertIn(message, out, name)
            self.assertEqual(self.texts(name), ["earlier"], out)

    def test_html_is_read_in_the_charset_it_declares(self):
        russian = "\u041f\u0440\u0438\u0432\u0435\u0442"
        for name, head, charset in (
            ("a.html", '<meta charset="windows-1251">', "cp1251"),
            ("b.htm", "<META HTTP-EQUIV=Content-Type CONTENT='text/html; charset=koi8-r'>", "koi8-r"),
            ("c.xhtml", '<?xml version="1.0" encoding="iso-8859-5"?>', "iso-8859-5"),
            ("d.html", '<!-- <meta charset="koi8-r"> --><meta charset=cp1251 />', "cp1251"),
            ("e.html", '<meta charset="iso-2022-jp">', "iso-2022-jp"),  # all ASCII bytes
        ):
            word = "\u65e5\u672c" if charset == "iso-2022-jp" else russian
            data = f"{head}<p>{word}</p>".encode(charset)
            self.assertEqual(self.ingest.read_text(Path(self.write_bytes(name, data))).split(),
                             [word], name)

    def test_html_saved_as_utf8_with_an_older_label(self):
        for label in ("iso-8859-1", "us-ascii", "utf-16", "utf8mb4"):
            data = f'<meta charset="{label}"><p>M\u00fcller</p>'.encode()
            text = self.ingest.read_text(Path(self.write_bytes("a.html", data)))
            self.assertEqual(text.split(), ["M\u00fcller"], label)

    def test_html_charset_that_cannot_be_used_is_refused(self):
        for label, message in (("klingon", "unknown charset klingon"),
                               ("rot13", "unknown charset rot13"),
                               ("punycode", "unknown charset punycode")):
            path = self.write_bytes("a.html", f'<meta charset="{label}">\u00e9'.encode("latin-1"))
            rc, out = self.run_main(path)
            self.assertEqual(rc, 1, out)
            self.assertIn(message, out)
        self.assertEqual(self.store.count("documents"), 0)

    def test_named_file_that_starts_as_a_pdf_is_read_as_one(self):
        for name in ("notes.txt", "report", "page.html"):
            with mock.patch.dict(sys.modules, {"pypdf": pypdf_stub("from the pdf")}):
                path = self.write_bytes(name, b"%PDF-1.7\n\x00\xe2\xe3")
                self.assertEqual(self.ingest.read_text(Path(path)), "from the pdf", name)

    # Storing

    def chunked(self, name, chunks, tag):
        """A file of this many chunks, every word of it marked with tag."""
        return self.write(name, " ".join(f"{tag}{i}" for i in range(448 * (chunks - 1) + 1)))

    def versions(self):
        """{chunk number: which version its text is from}."""
        return {p.payload["chunk_index"]: p.payload["text"][:3] for p in self.points()}

    def server(self, fails=lambda n: None):
        """Stand in for the embedding server; fails(n): the error status of request n."""
        sent = []

        def post(url, json, timeout):
            sent.append(json["input"][0])
            status = fails(len(sent))
            return vllm_error(status, "no") if status else fake_post(url, json, timeout)

        patch = mock.patch.object(self.ingest.requests, "post", post)
        patch.start()
        self.addCleanup(patch.stop)
        return sent

    def one_point_batches(self):
        patch = mock.patch.object(self.ingest, "BATCH_BYTES", 1)
        patch.start()
        self.addCleanup(patch.stop)

    def test_large_file_is_written_in_batches_below_qdrants_limit(self):
        sizes, embedded, seen = [], [], []
        real = self.store.upsert

        def upsert(collection_name, points):
            size = len(json.dumps([{"id": p.id, "vector": p.vector, "payload": p.payload}
                                   for p in points]))
            if size > 32 * 1024 * 1024:  # Qdrant's request limit
                raise RuntimeError("JSON payload is larger than allowed")
            sizes.append(size)
            seen.append(len(embedded))
            real(collection_name, points)

        def post(url, json, timeout):
            embedded.append(1)
            return response({"data": [{"embedding": [-0.012345678901234567] * 768}]})

        path = self.chunked("a.md", 2000, "new")
        with mock.patch.object(self.store, "upsert", upsert), \
                mock.patch.object(self.ingest.requests, "post", post):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.store.count("documents"), 2000)
        self.assertGreater(len(sizes), 1)
        self.assertLess(max(sizes), 9 * 1024 * 1024)
        self.assertLess(seen[0], 2000)  # written before the rest was embedded

    def test_chunk_that_fails_does_not_keep_the_old_text(self):
        self.one_point_batches()
        path = self.chunked("a.md", 4, "old")
        other = self.write("b.md", "other")
        self.run_main(path, other)
        self.chunked("a.md", 3, "new")
        for failing in (1, 2, 3):  # first, middle and last chunk
            self.server(lambda n, failing=failing: 500 if n == failing else None)
            rc, out = self.run_main(path)
            self.assertEqual(rc, 1, out)
            self.assertIn("only 2 of 3 chunks embedded; run again", out)
            want = {i: "new" for i in range(3) if i != failing - 1}
            got = self.versions_of("a.md")
            self.assertEqual(got, want, out)
            self.assertEqual(self.versions_of("b.md"), {0: "oth"})

    def versions_of(self, name):
        return {p.payload["chunk_index"]: p.payload["text"][:3] for p in self.points()
                if p.payload["filename"] == name}

    def test_file_of_which_nothing_can_be_embedded_keeps_its_old_version(self):
        path = self.chunked("a.md", 3, "old")
        self.run_main(path)
        self.chunked("a.md", 2, "new")
        for status in (500, 400):
            self.server(lambda n, status=status: status)
            rc, out = self.run_main(path)
            self.assertEqual(rc, 1, out)
            self.assertIn("any earlier version of it was left as it was", out)
            self.assertEqual(self.versions(), {0: "old", 1: "old", 2: "old"})

    def test_failed_first_write_keeps_the_old_version(self):
        path = self.chunked("a.md", 3, "old")
        self.run_main(path)
        self.chunked("a.md", 2, "new")
        with mock.patch.object(self.store, "upsert", side_effect=RuntimeError("disk full")):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"ERROR writing {path} to Qdrant: disk full", out)
        self.assertEqual(self.versions(), {0: "old", 1: "old", 2: "old"})

    def test_run_cut_off_between_requests_is_put_right_by_the_next(self):
        self.one_point_batches()
        real = self.store.upsert

        def cut_at_write(number):
            """A store whose write of this number never arrives."""
            writes = []

            def upsert(collection_name, points):
                writes.append(1)
                if len(writes) == number:
                    raise KeyboardInterrupt
                real(collection_name, points)

            return mock.patch.object(self.store, "upsert", upsert)

        for cut, patch in (
            ("before the delete",
             mock.patch.object(self.store, "delete", side_effect=KeyboardInterrupt)),
            ("at the second write", cut_at_write(2)),
            ("at the third write", cut_at_write(3)),
        ):
            path = self.chunked("a.md", 5, "old")
            self.run_main(path)
            self.chunked("a.md", 3, "new")
            with patch:
                rc, out = self.run_main(path)
            self.assertEqual(rc, 130, out)
            self.assertIn(f"While ingesting {path}: it may be stored only in part", out)
            left = self.versions()
            if cut != "before the delete":  # from the second write on, nothing old is left
                self.assertEqual(set(left.values()), {"new"}, left)
            rc, out = self.run_main(path)
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.versions(), {0: "new", 1: "new", 2: "new"}, cut)

    def test_failed_later_write_says_how_far_it_got(self):
        self.one_point_batches()
        path = self.chunked("a.md", 3, "old")
        self.run_main(path)
        self.chunked("a.md", 3, "new")
        real = self.store.upsert
        answers = [real, mock.Mock(side_effect=RuntimeError("gone"))]
        with mock.patch.object(self.store, "upsert", lambda **kw: answers.pop(0)(**kw)):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn("gone (1 chunks of the new version are stored; run again)", out)
        self.assertEqual(self.versions(), {0: "new"})

    def test_failed_removal_of_the_old_version_says_so(self):
        path = self.write("a.md", "one")
        with mock.patch.object(self.store, "delete", side_effect=RuntimeError("gone")):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"ERROR writing {path} to Qdrant: gone "
                      "(new chunks are stored, old ones may be left; run again)", out)

    def test_server_down_stops_the_run_and_loses_nothing(self):
        paths = [self.chunked(f"{n}.md", 3, "old") for n in "abcd"]
        self.run_main(*paths)
        for n in "abcd":
            self.chunked(f"{n}.md", 3, "new")
        sent = self.server(lambda n: 503)
        rc, out = self.run_main(*paths)
        self.assertEqual(rc, 1, out)
        self.assertEqual(len(sent), 6)  # and the test text
        self.assertIn(f"stopped: 5 embeddings in a row failed, the last in {paths[1]} "
                      "(its earlier version, if any, was left as it was), and so did a short "
                      "test.", out)
        self.assertNotIn("Total:", out)
        self.assertEqual(self.store.count("documents"), 12)
        self.assertEqual({p.payload["text"][:3] for p in self.points()}, {"old"})

    def test_server_down_stops_a_directory_run_too(self):
        for name in ("research", "code"):
            (self.dir / name).mkdir()
            for i in range(4):
                self.write(f"{name}/{i}.md", "one")
        sent = self.server(lambda n: 500)
        rc, out = self.run_directories("research", "code")
        self.assertEqual(rc, 1, out)
        self.assertEqual(len(sent), 6)  # and the test text
        self.assertIn("stopped: 5 embeddings", out)
        self.assertNotIn("Summary", out)

    def test_answers_that_are_not_an_outage_do_not_stop_the_run(self):
        path = self.chunked("a.md", 14, "new")
        for fails in (
            lambda n: 500 if n == 1 else None,  # a single one
            lambda n: None if n % 5 == 0 else 500,  # four in a row, again and again
            lambda n: 400,  # refusals of the text
            lambda n: 413,
            lambda n: 400 if n % 4 == 0 else 500,  # an answer about a text: the server is up
        ):
            sent = self.server(fails)
            rc, out = self.run_main(path)
            self.assertEqual(len(sent), 14, out)
            self.assertNotIn("stopped:", out)

    def test_server_lost_before_the_first_write_keeps_the_old_version(self):
        path = self.chunked("a.md", 9, "old")
        self.run_main(path)
        self.chunked("a.md", 9, "new")
        self.server(lambda n: 500 if n > 3 else None)
        rc, out = self.run_main(path)
        self.assertIn("stopped:", out)
        self.assertEqual(set(self.versions().values()), {"old"})

    def test_server_lost_after_a_write_leaves_no_old_text(self):
        path = self.chunked("a.md", 12, "old")
        self.run_main(path)
        self.chunked("a.md", 12, "new")
        three = len(json.dumps([[0.0] * 768, {"text": " ".join(["new000"] * 512)}])) * 2
        self.server(lambda n: 500 if n > 5 else None)  # two writes and one chunk waiting
        with mock.patch.object(self.ingest, "BATCH_BYTES", three):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn("(5 chunks of its new version are stored, the earlier one is removed)", out)
        self.assertEqual(self.versions(), dict.fromkeys(range(5), "new"))

    def test_one_client_per_run_with_time_for_writes(self):
        made = []

        def client(url, timeout):
            made.append(timeout)
            return self.store

        with mock.patch.object(self.ingest, "QdrantClient", client):
            self.run_main(self.write("a.md", "one"), self.write("b.md", "two"))
        self.assertEqual(made, [60])

    def test_write_that_timed_out_may_have_been_stored(self):
        class ReadTimeout(Exception):
            pass

        error = RuntimeError("timed out")
        error.source = ReadTimeout()  # qdrant-client's ResponseHandlingException
        path = self.write("a.md", "one")
        for call in ("upsert", "delete"):
            with mock.patch.object(self.store, call, side_effect=error):
                rc, out = self.run_main(path)
            self.assertEqual(rc, 1, out)
            self.assertIn(f"writing {path} to Qdrant: no answer within 60 s, so it is not "
                          "known whether it was stored; run again", out)

    def test_write_error_of_an_emptied_file_names_it(self):
        path = self.write("a.md", "")
        with mock.patch.object(self.store, "delete", side_effect=RuntimeError("boom")):
            rc, out = self.run_main(path)
        self.assertIn(f"ERROR writing {path} to Qdrant: boom", out)

    def test_missing_collection_is_found_before_any_work(self):
        self.store.missing.add("nope")
        sent = self.server()
        rc, out = self.run_main(self.write("a.md", "one"), self.write("b.md", "two"),
                                "--collection", "nope")
        self.assertEqual(rc, 1, out)
        self.assertEqual(out.count("no collection 'nope'"), 1, out)
        self.assertIn("setup-qdrant.py", out)
        self.assertEqual(sent, [])

    def test_missing_collection_fails_its_directory_only(self):
        self.store.missing.add("research")
        for name in ("research", "code"):
            (self.dir / name).mkdir()
            self.write(f"{name}/a.md", name)
        sent = self.server()
        rc, out = self.run_directories("research", "code")
        self.assertEqual(rc, 1, out)
        self.assertIn("no collection 'research'", out)
        self.assertEqual(sent, ["code"])

    def server_failing_on(self, word):
        """A server that answers 500 to texts with this word and embeds all others."""
        sent = []

        def post(url, json, timeout):
            sent.append(json["input"][0])
            return vllm_error(500, "no") if word in sent[-1] else fake_post(url, json, timeout)

        patch = mock.patch.object(self.ingest.requests, "post", post)
        patch.start()
        self.addCleanup(patch.stop)
        return sent

    def test_file_the_server_cannot_embed_does_not_hold_up_the_others(self):
        for name in ("research", "code"):
            (self.dir / name).mkdir()
        self.write("research/a.md", "bad " * 3000)  # 7 chunks
        self.write("research/b.md", "fine")
        self.write("code/c.md", "fine too")
        self.server_failing_on("bad")
        rc, out = self.run_directories("research", "code")
        self.assertEqual(rc, 1, out)
        self.assertNotIn("stopped:", out)
        self.assertIn("a.md: only 0 of 7 chunks embedded; run again", out)
        self.assertEqual(self.texts("research"), ["fine"])
        self.assertEqual(self.texts("code"), ["fine too"])

    def test_rest_of_a_file_is_embedded_when_the_test_text_works(self):
        path = self.chunked("a.md", 8, "new")
        sent = self.server(lambda n: 500 if n <= 5 else None)
        rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn("only 3 of 8 chunks embedded", out)
        self.assertEqual(sorted(self.versions()), [5, 6, 7])
        self.assertEqual(len(sent), 9)  # one request per chunk and the test text
        self.assertEqual(sent[5], self.ingest.PROBE_TEXT)

    def test_small_files_the_server_cannot_embed_do_not_stop_the_run(self):
        paths = [self.write(f"{i}.md", "bad") for i in range(6)] + [self.write("z.md", "fine")]
        sent = self.server_failing_on("bad")
        rc, out = self.run_main(*paths)
        self.assertEqual(rc, 1, out)
        # One test text, after the fifth: the count starts again when it works.
        self.assertEqual(len(sent), 8)
        self.assertIn("6 of 7 file(s) not ingested", out)
        self.assertEqual(self.texts(), ["fine"])

    def test_failed_write_of_a_stopping_run_is_shown_and_does_not_keep_it_going(self):
        path, later = self.chunked("a.md", 12, "new"), self.write("b.md", "later")
        three = len(json.dumps([[0.0] * 768, {"text": " ".join(["new000"] * 512)}])) * 2
        sent = self.server(lambda n: 500 if n > 5 else None)
        real = self.store.upsert
        answers = [real, real, mock.Mock(side_effect=RuntimeError("gone"))]
        with mock.patch.object(self.ingest, "BATCH_BYTES", three), \
                mock.patch.object(self.store, "upsert", lambda **kw: answers.pop(0)(**kw)):
            rc, out = self.run_main(path, later)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"ERROR writing {path} to Qdrant: gone (4 chunks of the new version", out)
        self.assertIn("stopped: 5 embeddings in a row failed", out)
        self.assertIn("4 chunks of its new version are stored", out)
        self.assertNotIn("later", sent)

    # A Qdrant that does not answer

    def timeout(self):
        class ReadTimeout(Exception):
            pass

        error = RuntimeError("timed out")
        error.source = ReadTimeout()
        return error

    def run_writes(self, call, outcomes, text="one"):
        """A run on one file per outcome (None: the request goes through)."""
        paths = [self.write(f"{i}.md", text) for i in range(len(outcomes))]
        real, left = getattr(self.store, call), list(outcomes)
        made = []

        def request(**kw):
            made.append(1)
            error = left.pop(0)
            if error:
                raise error
            return real(**kw)

        with mock.patch.object(self.store, call, request):
            rc, out = self.run_main(*paths)
        return rc, out, len(made)

    def test_qdrant_timeouts_in_a_row_stop_the_run(self):
        for call, text in (("upsert", "one"), ("delete", "one"), ("delete", "")):
            rc, out, made = self.run_writes(call, [self.timeout()] * 5, text)
            self.assertEqual((rc, made), (1, 3), out)
            self.assertIn("stopped: Qdrant did not answer in time 3 times in a row.", out)
            self.assertEqual(out.count("ERROR writing "), 3, out)
            self.assertNotIn("Total:", out)

    def test_other_qdrant_errors_do_not_stop_the_run(self):
        slow, refused = self.timeout(), RuntimeError("Unexpected Response: 400 (Bad Request)")
        for outcomes in ([refused] * 5,
                         [slow, slow, None, slow, slow],
                         [slow, slow, refused, slow, slow]):
            for call, text in (("upsert", "one"), ("delete", "")):
                rc, out, made = self.run_writes(call, outcomes, text)
                self.assertEqual(made, 5, out)
                self.assertNotIn("stopped:", out)

    def test_timed_out_collection_checks_count_too(self):
        names = ("research", "code", "security", "documents")
        for name in names:
            (self.dir / name).mkdir()
        check = mock.Mock(side_effect=self.timeout())
        with mock.patch.object(self.store, "collection_exists", check):
            rc, out = self.run_directories(*names)
        self.assertEqual((rc, check.call_count), (1, 3), out)
        self.assertIn("stopped: Qdrant did not answer in time", out)

    # HTML labels

    def labelled(self, label, data):
        return Path(self.write_bytes("a.html", f'<meta charset="{label}"><p>'.encode() + data))

    def test_html_labelled_latin1_or_ascii_is_read_as_windows_1252(self):
        text = "\u201cGr\u00fc\u00dfe\u201d \u20ac5"
        for label in ("iso-8859-1", "ISO_8859-1", "iso88591", "latin-1", "latin1", "l1", "cp819",
                      "us-ascii", "ascii", "x-cp1252", "windows-1252"):
            path = self.labelled(label, text.encode("cp1252"))
            self.assertEqual(self.ingest.read_text(path).split(), text.split(), label)

    def test_html_byte_that_windows_1252_does_not_define_is_refused(self):
        for label in ("iso-8859-1", "us-ascii"):
            with self.assertRaisesRegex(self.ingest.IngestError, r"not windows-1252 text \(byte"):
                self.ingest.read_text(self.labelled(label, b"\xfc \x81"))

    def test_utf8_page_labelled_latin1_is_read_as_utf8(self):
        text = "\u0101 \u010d"  # their UTF-8 holds bytes that windows-1252 does not define
        path = self.labelled("iso-8859-1", text.encode())
        self.assertEqual(self.ingest.read_text(path).split(), text.split())

    def test_ascii_html_with_a_label_that_cannot_be_used_is_read(self):
        for label in ("klingon", "rot13", "base64", "punycode", "undefined", "utf8mb4"):
            path = self.labelled(label, b"plain")
            self.assertEqual(self.ingest.read_text(path).split(), ["plain"], label)

    def test_summary_counts_what_was_skipped(self):
        research = self.folder_with_outside()
        rc, out = self.run_directories("research")
        self.assertNotIn("Skipped without reading", out)
        (research / "file.md").symlink_to(self.dir / "outside" / "other.md")
        (research / "away").symlink_to(self.dir / "outside")
        os.mkfifo(research / "pipe.md")
        self.no_hang()
        rc, out = self.run_directories("research")
        self.assertEqual(rc, 0, out)
        self.assertIn("Skipped without reading: 3 (", out)


    # Limits

    def pages_pdf(self, pages, words=10):
        """pypdf with a PDF of this many pages; returns it and the pages read so far."""
        read = []

        def page(n):
            def extract_text():
                read.append(n)
                return " ".join(f"p{n}w{i}" for i in range(words))
            return Obj(extract_text=extract_text)

        module = types.ModuleType("pypdf")
        module.PdfReader = lambda data: Obj(pages=[page(n) for n in range(pages)])
        return module, read

    def test_file_over_the_size_limit_is_passed_over_and_keeps_its_old_version(self):
        path = self.chunked("a.md", 2, "old")
        self.run_main(path)
        self.write("a.md", "new " * 300_000)  # 1.2 MB
        sent = self.server()
        rc, out = self.run_main(path, "--max-file-mb", "1")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"SKIP {path}: 1.1 MB, more than --max-file-mb 1; not read on, "
                      "any earlier version of it was left as it was", out)
        self.assertEqual(sent, [])
        self.assertEqual(self.versions(), {0: "old", 1: "old"})
        rc, out = self.run_main(path, "--max-file-mb", "0")  # no limit
        self.assertEqual(rc, 0, out)
        self.assertEqual(set(self.versions().values()), {"new"})

    def test_pdf_of_too_many_pages_is_not_read(self):
        pypdf, read = self.pages_pdf(5)
        path = self.write("a.pdf", "%PDF-1.7")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}):  # read here, to see the pages read
            rc, out = self.run_main(path, "--max-pages", "4", "--max-file-seconds", "0")
            self.assertEqual(rc, 1, out)
            self.assertIn(f"SKIP {path}: 5 pages, more than --max-pages 4", out)
            self.assertEqual(read, [])
            self.assertEqual(self.store.count("documents"), 0)
            rc, out = self.run_main(path, "--max-pages", "5", "--max-file-seconds", "0")
        self.assertEqual(rc, 0, out)
        self.assertEqual(read, [0, 1, 2, 3, 4])

    def test_text_of_too_many_chunks_is_not_embedded(self):
        path = self.chunked("a.md", 3, "new")
        sent = self.server()
        rc, out = self.run_main(path, "--max-chunks", "2")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"SKIP {path}: more than 2 chunks, the limit of --max-chunks", out)
        self.assertIn("ERROR: 1 of 1 file(s) not ingested", out)
        self.assertEqual(sent, [])
        rc, out = self.run_main(path, "--max-chunks", "3")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(sent), 3)

    def test_pdf_is_read_only_until_it_is_over_the_chunk_limit(self):
        pypdf, read = self.pages_pdf(1000, words=448)  # about a chunk a page
        sent = self.server()
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}):  # read here, to see the pages read
            rc, out = self.run_main(self.write("a.pdf", "%PDF-1.7"), "--max-chunks", "5",
                                    "--max-file-seconds", "0")
        self.assertEqual(rc, 1, out)
        self.assertIn("more than 5 chunks", out)
        self.assertLess(len(read), 10)
        self.assertEqual(sent, [])

    def test_limits_have_defaults_and_refuse_bad_values(self):
        args = self.ingest.parse_args([])
        self.assertEqual((args.max_file_mb, args.max_pages, args.max_chunks),
                         (self.ingest.MAX_FILE_MB, self.ingest.MAX_PAGES, self.ingest.MAX_CHUNKS))
        self.assertGreater(min(args.max_file_mb, args.max_pages, args.max_chunks), 0)
        with mock.patch.object(self.ingest, "MAX_CHUNKS", 2):
            rc, out = self.run_main(self.chunked("a.md", 3, "new"))
        self.assertIn("more than 2 chunks", out)
        for option in ("--max-file-mb", "--max-pages", "--max-chunks"):
            for bad in ("-1", "x"):
                rc, out = self.run_main("a.md", option, bad)
                self.assertEqual(rc, 2, out)

    def test_directory_run_passes_over_files_over_a_limit_and_says_so(self):
        (self.dir / "research").mkdir()
        self.chunked("research/big.md", 3, "big")
        self.write("research/small.md", "small")
        with mock.patch.object(self.ingest, "MAX_CHUNKS", 2):
            rc, out = self.run_directories("research")
        self.assertEqual(rc, 0, out)
        self.assertIn("SKIP ", out)
        self.assertIn("Skipped for a limit: 1 (see the SKIP lines above)", out)
        self.assertEqual(self.texts("research"), ["small"])

    def slow_pdf(self, work):
        """pypdf whose extract_text writes the reading process's id to a file, then calls
        work(); returns it and that file."""
        pid = self.dir / f"reader-{len(list(self.dir.glob('reader-*')))}"

        def extract_text():
            pid.write_text(str(os.getpid()))
            work()
            return "late text"

        module = types.ModuleType("pypdf")
        module.PdfReader = lambda data: Obj(pages=[Obj(extract_text=extract_text)])
        return module, pid

    def assert_ended(self, pid_file):
        pid = int(pid_file.read_text())
        self.assertNotEqual(pid, os.getpid())
        with self.assertRaises(ProcessLookupError):  # ended, and waited for
            os.kill(pid, 0)
        self.assertEqual(multiprocessing.active_children(), [])

    def test_file_that_takes_too_long_is_passed_over_and_the_run_goes_on(self):
        old = self.write("a.pdf", "%PDF-1.7")
        earlier = pypdf_stub(" ".join(f"old{i}" for i in range(449)))  # 2 chunks
        with mock.patch.dict(sys.modules, {"pypdf": earlier}):
            rc, out = self.run_main(old)
        self.assertEqual((rc, self.versions_of("a.pdf")), (0, {0: "old", 1: "old"}), out)

        def blocked():
            time.sleep(600)

        def busy():
            sum(range(10 ** 15))

        self.no_hang(60)
        for work in (blocked, busy):
            pypdf, pid = self.slow_pdf(work)
            sent = self.server()
            started = time.monotonic()
            with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
                rc, out = self.run_main(old, self.write("b.md", "next"), "--max-file-seconds", "1")
            self.assertLess(time.monotonic() - started, 30, out)
            self.assertEqual(rc, 1, out)
            self.assertIn(f"SKIP {old}: took longer than 1 s, the limit of --max-file-seconds; "
                          "not read on, any earlier version of it was left as it was", out)
            self.assertIn("b.md: 1 chunks", out)
            self.assertEqual(sent, ["next"])
            self.assertEqual(self.versions_of("a.pdf"), {0: "old", 1: "old"})
            self.assert_ended(pid)

    def test_directory_run_counts_a_file_that_took_too_long(self):
        (self.dir / "research").mkdir()
        self.write_bytes("research/slow.pdf", b"%PDF-1.7")
        self.write("research/small.md", "small")
        pypdf, pid = self.slow_pdf(lambda: time.sleep(600))
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}), \
                mock.patch.object(self.ingest, "MAX_FILE_SECONDS", 1):
            rc, out = self.run_directories("research")
        self.assertEqual(rc, 0, out)
        self.assertIn("slow.pdf: took longer than 1 s", out)
        self.assertIn("Skipped for a limit: 1 (see the SKIP lines above)", out)
        self.assertEqual(self.texts("research"), ["small"])
        self.assert_ended(pid)

    def test_file_read_in_time_is_ingested_as_before(self):
        pypdf, pid = self.slow_pdf(lambda: time.sleep(0.2))
        path = self.write("a.pdf", "%PDF-1.7")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
            rc, out = self.run_main(path, "--max-file-seconds", "30")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.texts(), ["late text"])
        self.assert_ended(pid)

    def test_errors_and_notes_of_the_reading_process_are_shown(self):
        broken = types.ModuleType("pypdf")
        broken.PdfReader = mock.Mock(side_effect=ValueError("no xref table"))
        for pages, message in ((pypdf_stub("half \ud800"), "NOTE"),
                               (broken, "ERROR reading")):
            path = self.write("a.pdf", "%PDF-1.7")
            with mock.patch.dict(sys.modules, {"pypdf": pages}):
                rc, out = self.run_main(path)
            self.assertIn(f"{message} {path}", out)
        self.assertIn(f"ERROR reading {path}: no xref table\n", out)

    def test_reading_process_that_dies_fails_its_file_only(self):
        pypdf, pid = self.slow_pdf(lambda: os._exit(3))
        path = self.write("a.pdf", "%PDF-1.7")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
            rc, out = self.run_main(path, self.write("b.md", "next"))
        self.assertEqual(rc, 1, out)
        self.assertIn(f"ERROR {path}: the process reading it ended without an answer "
                      "(exit code 3)", out)
        self.assertEqual(self.texts(), ["next"])

    def test_time_limit_has_a_default_and_refuses_bad_values(self):
        self.assertEqual(self.ingest.parse_args([]).max_file_seconds,
                         self.ingest.MAX_FILE_SECONDS)
        self.assertGreater(self.ingest.MAX_FILE_SECONDS, 0)
        for bad in ("-1", "x", "1.5"):
            rc, out = self.run_main("a.md", "--max-file-seconds", bad)
            self.assertEqual(rc, 2, out)
        most = self.ingest.MOST_FILE_SECONDS
        self.assertEqual(self.ingest.parse_args(["--max-file-seconds", str(most)])
                         .max_file_seconds, most)
        for large in (most + 1, 2147484, 10 ** 12):  # the wait would fail for every file
            rc, out = self.run_main("a.md", "--max-file-seconds", str(large))
            self.assertEqual(rc, 2, out)
            self.assertIn(f"--max-file-seconds: at most {most} (a day); 0 for no limit", out)

    def test_largest_time_limit_reads_files(self):
        path = self.write("a.md", "one")
        rc, out = self.run_main(path, "--max-file-seconds", str(self.ingest.MOST_FILE_SECONDS))
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.texts(), ["one"])

    def test_reading_process_is_forked_on_linux(self):
        # So it sees what this process has loaded, without importing the script by name.
        real = multiprocessing.get_context
        methods = []

        def get_context(method=None):
            methods.append(method)
            return real(method)

        with mock.patch.object(self.ingest.multiprocessing, "get_context", get_context):
            rc, out = self.run_main(self.write("a.md", "one"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(methods, ["fork" if sys.platform == "linux" else "spawn"])

    def test_sigterm_ends_the_reading_process_not_only_the_run(self):
        def stopped():
            os.kill(os.getpid(), signal.SIGTERM)  # as kill or systemd may send it
            time.sleep(30)

        pypdf, pid = self.slow_pdf(stopped)
        path = self.write("a.pdf", "%PDF-1.7")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
            rc, out = self.run_main(path, "--max-file-seconds", "20")
        self.assertIn(f"ERROR {path}: the process reading it ended without an answer "
                      f"(exit code {-signal.SIGTERM})", out)
        self.assert_ended(pid)

    def read_alone(self, path, seconds):
        """read_in_child in a process of its own, as if the run were gone: returns the
        process (started) and the run's end of its pipe, closed."""
        context = multiprocessing.get_context("fork")
        receive, send = context.Pipe(duplex=False)
        child = context.Process(target=self.ingest.read_in_child, args=(
            receive, send, os.getpid(), seconds, Path(path), Path(path).resolve(), (0, 0, 0)))
        child.start()
        self.addCleanup(lambda: (child.kill(), child.join()))
        send.close()
        receive.close()  # nobody reads the answer
        return child

    def test_reading_process_ends_itself_after_the_limit(self):
        pypdf, pid = self.slow_pdf(lambda: sum(range(10 ** 15)))  # busy in one call
        path = self.write("a.pdf", "%PDF-1.7")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}), \
                mock.patch.object(self.ingest, "CHILD_GRACE", 1):
            started = time.monotonic()
            child = self.read_alone(path, 1)
            child.join(timeout=20)
        self.assertEqual(child.exitcode, -signal.SIGALRM)
        self.assertLess(time.monotonic() - started, 10)

    def test_reading_process_does_not_wait_for_good_on_a_reader_that_is_gone(self):
        path = self.write("a.md", "word " * 400_000)  # an answer far larger than a pipe holds
        child = self.read_alone(path, 600)
        child.join(timeout=20)
        self.assertIsNotNone(child.exitcode, "still writing its answer")

    def test_memory_stays_a_few_times_the_file_size(self):
        size = 4 * 1024 * 1024
        words = self.dir / "words.txt"
        with open(words, "w") as f:
            f.write(" ".join(f"w{i}" for i in range(size // 8)).ljust(size))
        line = self.write("line.txt", "x" * size)  # one word, cut into pieces
        written = []
        # Qdrant and a model hold the points and vectors elsewhere.
        small = response({"data": [{"embedding": [0.0] * 8}]})
        with mock.patch.object(self.store, "upsert", lambda collection_name, points:
                               written.append(len(points))), \
                mock.patch.object(self.ingest.requests, "post", lambda *a, **k: small):
            # Read here, and in a child process: then this one holds only what it sent.
            for path, seconds in itertools.product((str(words), line), ("0", "60")):
                written.clear()
                tracemalloc.start()
                try:
                    rc, out = self.run_main(path, "--max-chunks", "0",
                                            "--max-file-seconds", seconds)
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
                self.assertEqual(rc, 0, out)
                self.assertGreater(sum(written), 500)
                self.assertLess(peak, 5 * size, f"{path}: {peak / size:.1f} times the size")

    def test_chunks_are_the_same_when_words_are_split_in_parts(self):
        text = " ".join(f"w{i}" + "x" * (i % 7) for i in range(3000)) + " " + "y" * 9000
        whole = self.ingest.chunk_text(text)
        with mock.patch.object(self.ingest, "WORDS_AT_ONCE", 5):
            self.assertEqual(self.ingest.chunk_text(text), whole)
            parts = [text[:5000], text[5000:12000], text[12000:]]
            self.assertEqual(list(self.ingest.iter_chunks(parts)),
                             self.ingest.chunk_text("\n".join(parts)))

    # Encrypted PDFs

    def test_pdf_with_aes_says_to_install_cryptography(self):
        class DependencyError(Exception):  # pypdf.errors.DependencyError
            pass

        missing = DependencyError("cryptography>=3.1 is required for AES algorithm")
        at_open = types.ModuleType("pypdf")
        at_open.PdfReader = mock.Mock(side_effect=missing)
        at_page = types.ModuleType("pypdf")

        def extract_text():
            raise missing

        at_page.PdfReader = lambda data: Obj(pages=[Obj(extract_text=extract_text)])
        for pypdf in (at_open, at_page):
            path = self.write("a.pdf", "%PDF-1.7")
            with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
                rc, out = self.run_main(path, self.write("b.md", "other"))
            self.assertEqual(rc, 1, out)
            self.assertIn(f"ERROR {path}: the PDF is encrypted (AES), and reading it needs "
                          "the cryptography package. Install it with:", out)
            self.assertIn("pip install requests qdrant-client pypdf cryptography", out)
            self.assertEqual(self.texts(), ["other"])

    def test_pdf_with_a_password_says_so(self):
        class FileNotDecryptedError(Exception):  # pypdf.errors.FileNotDecryptedError
            pass

        pypdf = types.ModuleType("pypdf")
        pypdf.PdfReader = mock.Mock(side_effect=FileNotDecryptedError("File has not been decrypted"))
        path = self.write("a.pdf", "%PDF-1.7")
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
            rc, out = self.run_main(path)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"ERROR {path}: the PDF needs a password to open", out)

    def test_install_instructions_include_cryptography(self):
        root = SCRIPT.parents[1]
        for name in ("scripts/README.md", "scripts/deploy-phase09.sh",
                     "scripts/validate-phase09.sh", "plan/deployment/phase09-storage-rag.md"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertIn("requests qdrant-client pypdf cryptography", text, name)
        self.assertIn("pypdf cryptography", self.ingest.INSTALL_HINT)

    # Stopping and output

    def test_ctrl_c_prints_a_short_summary(self):
        real = self.ingest.get_embedding

        def embed(text):
            if text == "second":
                raise KeyboardInterrupt
            return real(text)

        first, second = self.write("a.md", "first"), self.write("b.md", "second")
        before = signal.getsignal(signal.SIGTERM)
        with mock.patch.object(self.ingest, "get_embedding", embed):
            rc, out = self.run_main(first, second, self.write("c.md", "third"))
        self.assertEqual(rc, 130, out)
        self.assertIn("=== Stopped by Ctrl-C ===", out)
        self.assertIn(f"While ingesting {second}: it may be stored only in part", out)
        self.assertIn("Before that: 1 file(s) ingested (1 chunks), 0 failed, 0 skipped.", out)
        self.assertIn("Run the same command again to finish.", out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.texts(), ["first"])
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_sigterm_prints_a_short_summary(self):
        real = self.ingest.get_embedding

        def embed(text):
            if text == "second":
                signal.raise_signal(signal.SIGTERM)
            return real(text)

        first, second = self.write("a.md", "first"), self.write("b.md", "second")
        with mock.patch.object(self.ingest, "get_embedding", embed):
            rc, out = self.run_main(first, second)
        self.assertEqual(rc, 143, out)
        self.assertIn("=== Stopped by SIGTERM ===", out)
        self.assertIn(f"While ingesting {second}", out)
        self.assertIn("Before that: 1 file(s) ingested (1 chunks), 0 failed, 0 skipped.", out)
        self.assertNotIn("Traceback", out)

    def test_ctrl_c_before_any_file_says_nothing_was_ingested(self):
        with mock.patch.object(self.ingest.requests, "get", side_effect=KeyboardInterrupt):
            rc, out = self.run_main(self.write("a.md", "first"))
        self.assertEqual(rc, 130, out)
        self.assertIn("Nothing was ingested.", out)

    CHILD = """
import signal, sys, time
from pathlib import Path
signal.signal(signal.SIGINT, signal.default_int_handler)  # also when the parent ignores it
sys.path.insert(0, sys.argv[1])
import test_ingest_documents as t
ingest = t.load(t.Store())
def post(url, json, timeout):
    if json["input"][0] == "slow":
        Path(sys.argv[2]).touch()
        time.sleep(60)
    return t.fake_post(url, json, timeout)
ingest.requests.post = post
ingest.main(sys.argv[3:])
"""

    def test_output_comes_line_by_line_through_a_pipe_and_a_stop_is_summed_up(self):
        first, slow = self.write("a.md", "first"), self.write("b.md", "slow")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        for sig, rc, why in ((signal.SIGTERM, 143, "SIGTERM"), (signal.SIGINT, 130, "Ctrl-C")):
            waiting = self.dir / f"waiting-{why}"
            proc = subprocess.Popen(
                [sys.executable, "-c", self.CHILD, str(SCRIPT.parent / "tests"), str(waiting),
                 first, slow],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
            self.addCleanup(proc.kill)
            self.addCleanup(proc.stdout.close)
            lines = queue.Queue()

            def read(proc=proc, lines=lines):
                for line in proc.stdout:
                    lines.put(line)

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            seen = []
            deadline = time.monotonic() + 30
            while not any("a.md: 1 chunks" in x for x in seen):  # while the run goes on
                try:
                    seen.append(lines.get(timeout=max(deadline - time.monotonic(), 0.01)))
                except queue.Empty:
                    self.fail(f"no output through the pipe while it ran: {seen}")
            while not waiting.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            proc.send_signal(sig)
            self.assertEqual(proc.wait(timeout=30), rc)
            reader.join(timeout=10)
            while not lines.empty():
                seen.append(lines.get())
            out = "".join(seen)
            self.assertIn(f"=== Stopped by {why} ===", out)
            self.assertIn(f"While ingesting {slow}", out)
            self.assertIn("Before that: 1 file(s) ingested (1 chunks)", out)
            self.assertNotIn("Traceback", out)


    def test_second_ctrl_c_does_not_cut_the_summary_short(self):
        real = self.ingest.stopped_summary

        def summary(run, why):
            signal.raise_signal(signal.SIGINT)
            real(run, why)

        with mock.patch.object(self.ingest.requests, "get", side_effect=KeyboardInterrupt), \
                mock.patch.object(self.ingest, "stopped_summary", summary):
            rc, out = self.run_main(self.write("a.md", "first"))
        self.assertEqual(rc, 130, out)
        self.assertIn("Nothing was ingested.", out)

    # The reader of the output goes away

    CHILD_GONE = """
import signal, sys, time
from pathlib import Path
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # as a shell may leave it
sys.path.insert(0, sys.argv[1])
import test_ingest_documents as t
store = t.Store()
ingest = t.load(store)
marks = Path(sys.argv[2])
def post(url, json, timeout):
    text = json["input"][0]
    if text in ("file 0", "slow"):
        (marks / text).touch()
        if text == "slow":
            time.sleep(60)
        deadline = time.monotonic() + 30
        while not (marks / "gone").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    return t.fake_post(url, json, timeout)
ingest.requests.post = post
try:
    ingest.main(sys.argv[3:])
finally:
    (marks / "stored").write_text(str(store.count("documents")))
"""

    def run_reader_gone(self, files, stderr, signal_at=None):
        """Run the script in a child whose stdout reader reads one line and goes away;
        signal_at: (signal, the text whose embedding it is sent at)."""
        marks = Path(tempfile.mkdtemp(dir=self.dir))
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        proc = subprocess.Popen(
            [sys.executable, "-c", self.CHILD_GONE, str(SCRIPT.parent / "tests"), str(marks),
             *files],
            stdout=subprocess.PIPE, stderr=stderr, text=True, env=env)
        self.addCleanup(proc.kill)
        if proc.stderr:
            self.addCleanup(proc.stderr.close)
        first = proc.stdout.readline()  # like | head -1
        proc.stdout.close()
        if signal_at:
            sig, text = signal_at
            if text != "file 0":  # the child waits there until the reader is gone
                (marks / "gone").touch()
            deadline = time.monotonic() + 30
            while not (marks / text).exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            proc.send_signal(sig)
        (marks / "gone").touch()
        rc = proc.wait(timeout=60)
        err = proc.stderr.read() if proc.stderr else ""
        stored = marks / "stored"
        return rc, first, err, int(stored.read_text()) if stored.exists() else None

    def small_files(self, count):
        return [self.write(f"f{i}.md", f"file {i}") for i in range(count)]

    def test_run_goes_on_when_the_reader_of_its_output_goes_away(self):
        files = self.small_files(30)
        for stderr in (subprocess.PIPE, subprocess.STDOUT):  # stderr open; closed too
            rc, first, err, stored = self.run_reader_gone(files, stderr)
            self.assertEqual(first, "=== Document Ingestion to Qdrant ===\n")
            self.assertEqual((rc, stored), (0, 30), err)
            self.assertNotIn("Traceback", err)
            if stderr == subprocess.PIPE:  # what stdout could not take
                self.assertIn("Total: 30 chunks ingested into 'documents'", err)

    def test_run_goes_on_after_sighup(self):
        files = self.small_files(30)
        rc, first, err, stored = self.run_reader_gone(
            files, subprocess.PIPE, (signal.SIGHUP, "file 0"))
        self.assertEqual((rc, stored), (0, 30), err)
        self.assertNotIn("Traceback", err)

    def test_ctrl_c_after_the_reader_went_away_still_sums_up(self):
        files = self.small_files(5) + [self.write("slow.md", "slow")]
        rc, first, err, stored = self.run_reader_gone(
            files, subprocess.PIPE, (signal.SIGINT, "slow"))
        self.assertEqual((rc, stored), (130, 5), err)
        self.assertIn("=== Stopped by Ctrl-C ===", err)
        self.assertIn("Before that: 5 file(s) ingested (5 chunks)", err)
        self.assertNotIn("Traceback", err)

    def run_stopped(self, stderr):
        """CHILD stopped by Ctrl-C while it embeds its second file; returns its output."""
        first, slow = self.write("a.md", "first"), self.write("b.md", "slow")
        waiting = Path(tempfile.mkdtemp(dir=self.dir)) / "waiting"
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        proc = subprocess.Popen(
            [sys.executable, "-c", self.CHILD, str(SCRIPT.parent / "tests"), str(waiting),
             first, slow],
            stdout=subprocess.PIPE, stderr=stderr, text=True, env=env)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        while not waiting.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130, out + (err or ""))
        return out, err

    def test_summary_of_a_stop_goes_to_stderr_too_when_stdout_is_no_terminal(self):
        # | tee or | cat get the same Ctrl-C and mostly lose what is sent to them
        out, err = self.run_stopped(subprocess.PIPE)
        for stream in (out, err):
            self.assertIn("=== Stopped by Ctrl-C ===", stream)
            self.assertIn("Before that: 1 file(s) ingested (1 chunks)", stream)
            self.assertIn("Run the same command again to finish.\n", stream)
        self.assertNotIn("a.md: 1 chunks", err)  # only the summary
        self.assertNotIn("Traceback", err)

    def test_summary_of_a_stop_comes_once_when_stderr_is_stdout(self):
        out, _ = self.run_stopped(subprocess.STDOUT)  # 2>&1
        self.assertEqual(out.count("=== Stopped by Ctrl-C ==="), 1, out)
        self.assertEqual(out.count("Run the same command again to finish."), 1, out)

    def test_whole_line_goes_to_stderr_when_stdout_fails(self):
        read, write = os.pipe()
        os.close(read)  # the reader went away
        stdout = io.TextIOWrapper(io.FileIO(write, "w"), line_buffering=True)
        self.addCleanup(stdout.close)
        stderr = io.StringIO()
        out = self.ingest.Output(stdout, stderr)
        print("  ERROR a.md: the first line after the reader went away", file=out)
        print("next", file=out)
        out.write("no line end yet")
        out.flush()
        self.assertEqual(stderr.getvalue(), "  ERROR a.md: the first line after the reader "
                         "went away\nnext\nno line end yet")
        class Gone(io.StringIO):
            def flush(self):
                raise BrokenPipeError(32, "Broken pipe")

        stderr = io.StringIO()
        out = self.ingest.Output(Gone(), stderr)
        out.write("started, ")
        out.flush()
        self.assertEqual(stderr.getvalue(), "started, ")

    def test_summary_copy_only_when_it_can_help(self):
        wanted = self.ingest.summary_copy_wanted
        pipes = [os.pipe() for _ in range(2)]
        for pair in pipes:
            self.addCleanup(lambda pair=pair: [os.close(fd) for fd in pair])
        one, other = (Obj(isatty=lambda: False, fileno=lambda w=w: w) for _, w in pipes)
        self.assertTrue(wanted(one, other))  # | tee, stderr elsewhere
        self.assertFalse(wanted(one, one))  # 2>&1
        terminal = Obj(isatty=lambda: True, fileno=one.fileno)
        self.assertFalse(wanted(terminal, other))  # the terminal shows it already

    def test_summary_copy_is_not_doubled_when_stdout_fails(self):
        read, write = os.pipe()
        os.close(read)
        stdout = io.TextIOWrapper(io.FileIO(write, "w"), line_buffering=True)
        self.addCleanup(stdout.close)
        stderr = io.StringIO()
        out = self.ingest.Output(stdout, stderr)
        out.copy = True
        print("=== Stopped by Ctrl-C ===", file=out)
        print("Run the same command again to finish.", file=out)
        self.assertEqual(stderr.getvalue(), "=== Stopped by Ctrl-C ===\n"
                         "Run the same command again to finish.\n")

    CHILD_READING = """
import signal, sys, time, types, os
from pathlib import Path
signal.signal(signal.SIGINT, signal.default_int_handler)
sys.path.insert(0, sys.argv[1])
import test_ingest_documents as t
ingest = t.load(t.Store())
def extract_text():
    Path(sys.argv[2]).write_text(str(os.getpid()))
    time.sleep(600)
pypdf = types.ModuleType("pypdf")
pypdf.PdfReader = lambda data: t.Obj(pages=[t.Obj(extract_text=extract_text)])
sys.modules["pypdf"] = pypdf
ingest.main(sys.argv[3:])
"""

    def test_stop_while_a_file_is_read_ends_the_reading_process(self):
        path = self.write("a.pdf", "%PDF-1.7")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        for sig, rc in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            pid_file = Path(tempfile.mkdtemp(dir=self.dir)) / "pid"
            proc = subprocess.Popen(
                [sys.executable, "-c", self.CHILD_READING, str(SCRIPT.parent / "tests"),
                 str(pid_file), path],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
            self.addCleanup(proc.kill)
            deadline = time.monotonic() + 30
            while not pid_file.exists() or not pid_file.read_text():
                self.assertLess(time.monotonic(), deadline, "the file was not read")
                time.sleep(0.05)
            reader = int(pid_file.read_text())
            self.addCleanup(end_process, reader)
            proc.send_signal(sig)  # to the run only, not to its group as Ctrl-C would
            out, _ = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, rc, out)
            self.assertIn(f"While ingesting {path}", out)
            self.assertNotIn("Traceback", out)
            self.assertFalse(alive(reader))

    def test_reading_process_ends_with_a_run_that_is_killed(self):
        # SIGKILL, or the kernel when memory runs out: the run cannot end it.
        path = self.write("a.pdf", "%PDF-1.7")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        pid_file = Path(tempfile.mkdtemp(dir=self.dir)) / "pid"
        proc = subprocess.Popen(
            [sys.executable, "-c", self.CHILD_READING, str(SCRIPT.parent / "tests"),
             str(pid_file), path, "--max-file-seconds", "600"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        while not pid_file.exists() or not pid_file.read_text():
            self.assertLess(time.monotonic(), deadline, "the file was not read")
            time.sleep(0.05)
        reader = int(pid_file.read_text())
        self.addCleanup(end_process, reader)
        proc.kill()
        proc.communicate(timeout=10)  # the reading process does not hold the output open
        deadline = time.monotonic() + 10
        while alive(reader):
            self.assertLess(time.monotonic(), deadline, "the reading process is still there")
            time.sleep(0.05)

    CHILD_MANY = """
import signal, sys
signal.signal(signal.SIGINT, signal.default_int_handler)
sys.path.insert(0, sys.argv[1])
import test_ingest_documents as t
ingest = t.load(t.Store())
ingest.main(sys.argv[2:])
"""

    def test_stop_at_any_moment_of_a_run_of_many_files_stops_it(self):
        files = [self.write(f"f{i}.md", f"file {i}") for i in range(400)]
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        rand = random.Random(1067)
        for n in range(40):
            sig, rc = ((signal.SIGINT, 130), (signal.SIGTERM, 143))[n % 2]
            proc = subprocess.Popen(
                [sys.executable, "-c", self.CHILD_MANY, str(SCRIPT.parent / "tests"), *files],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
            self.addCleanup(proc.kill)
            for line in proc.stdout:  # the files have started
                if ": 1 chunks" in line:
                    break
            time.sleep(rand.uniform(0, 0.2))
            proc.send_signal(sig)
            out = line + proc.stdout.read()
            self.assertEqual(proc.wait(timeout=60), rc, f"run {n}, {sig!r}:\n{out[-2000:]}")
            self.assertIn("=== Stopped by ", out)

    CHILD_NO_INT = """
import signal, sys
signal.signal(signal.SIGINT, signal.SIG_IGN)  # as for a background job of a script
sys.path.insert(0, sys.argv[1])
import test_ingest_documents as t
ingest = t.load(t.Store())
ingest.main(sys.argv[2:])
"""

    def test_run_started_with_ctrl_c_ignored_goes_on_after_it(self):
        files = [self.write(f"f{i}.md", f"file {i}") for i in range(400)]
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        proc = subprocess.Popen(
            [sys.executable, "-c", self.CHILD_NO_INT, str(SCRIPT.parent / "tests"), *files],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        self.addCleanup(proc.kill)
        for line in proc.stdout:
            if ": 1 chunks" in line:
                break
        proc.send_signal(signal.SIGINT)
        time.sleep(0.3)
        self.assertIsNone(proc.poll(), "stopped by an ignored Ctrl-C")
        proc.send_signal(signal.SIGTERM)
        out = line + proc.stdout.read()
        self.assertEqual(proc.wait(timeout=60), 143, out[-2000:])

    def test_stop_that_was_lost_on_the_way_still_stops_the_run(self):
        # As in a finalizer, where Python prints "Exception ignored" and goes on.
        real = self.ingest.get_embedding
        sent = []

        def embed(text):
            sent.append(text)
            if text == "second":
                try:
                    signal.raise_signal(signal.SIGTERM)
                except self.ingest.Stopped:
                    pass
            return real(text)

        files = [self.write(f"{n}.md", n) for n in ("first", "second", "third")]
        with mock.patch.object(self.ingest, "get_embedding", embed):
            rc, out = self.run_main(*files)
        self.assertEqual(rc, 143, out)
        self.assertIn("=== Stopped by SIGTERM ===", out)
        self.assertEqual(sent, ["first", "second"])

    def test_warnings_of_the_reading_process_are_shown(self):
        def extract_text():
            logging.getLogger("pypdf._reader").warning("Ignoring wrong pointing object 6 0")
            return "the readable part"

        pypdf = types.ModuleType("pypdf")
        pypdf.PdfReader = lambda data: Obj(pages=[Obj(extract_text=extract_text)])
        path = self.write("a.pdf", "%PDF-1.7")
        for seconds in ("60", "0"):  # in a reading process, and here
            with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
                rc, out = self.run_main(path, "--max-file-seconds", seconds)
            self.assertEqual(rc, 0, out)
            self.assertIn("Ignoring wrong pointing object 6 0", out)

    CHILD_WARNS = """
import logging, sys, time, types
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import test_ingest_documents as t
store = t.Store()
ingest = t.load(store)
marks = Path(sys.argv[2])
def extract_text():
    (marks / "reading").touch()
    deadline = time.monotonic() + 30
    while not (marks / "gone").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    logging.getLogger("pypdf._reader").warning("Ignoring wrong pointing object 6 0")
    return "the readable part"
pypdf = types.ModuleType("pypdf")
pypdf.PdfReader = lambda data: t.Obj(pages=[t.Obj(extract_text=extract_text)])
sys.modules["pypdf"] = pypdf
try:
    ingest.main(sys.argv[3:])
finally:
    (marks / "stored").write_text(str(store.count("documents")))
"""

    def test_warnings_nobody_can_read_do_not_fail_the_files(self):
        files = [self.write(f"{n}.pdf", "%PDF-1.7") for n in ("a", "b")]
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        for case in ("2>&1 reader gone", "stderr reader gone", "2>&-"):
            marks = Path(tempfile.mkdtemp(dir=self.dir))
            streams = {"stdout": subprocess.PIPE}
            if case == "2>&1 reader gone":
                streams["stderr"] = subprocess.STDOUT
            elif case == "stderr reader gone":
                read, write = os.pipe()
                os.close(read)
                streams["stderr"] = write
            else:
                streams["preexec_fn"] = lambda: os.close(2)
            proc = subprocess.Popen(
                [sys.executable, "-c", self.CHILD_WARNS, str(SCRIPT.parent / "tests"),
                 str(marks), *files], text=True, env=env, **streams)
            self.addCleanup(proc.kill)
            self.addCleanup(proc.stdout.close)
            if case == "stderr reader gone":
                os.close(write)
            deadline = time.monotonic() + 30
            while not (marks / "reading").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            if case == "2>&1 reader gone":  # while the first file is read
                proc.stdout.close()
            (marks / "gone").touch()
            out = "" if proc.stdout.closed else proc.stdout.read()
            self.assertEqual(proc.wait(timeout=60), 0, f"{case}:\n{out}")
            self.assertEqual((marks / "stored").read_text(), "2", f"{case}:\n{out}")

    def test_reading_process_does_not_hold_the_runs_output(self):
        # A reader such as | tee waits until every writer of its pipe is gone.
        seen = self.dir / "fds"

        def extract_text():
            seen.write_text(" ".join(os.readlink(f"/proc/self/fd/{fd}") for fd in (0, 1, 2)))
            return "text"

        pypdf = types.ModuleType("pypdf")
        pypdf.PdfReader = lambda data: Obj(pages=[Obj(extract_text=extract_text)])
        with mock.patch.dict(sys.modules, {"pypdf": pypdf}):
            rc, out = self.run_main(self.write("a.pdf", "%PDF-1.7"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(seen.read_text(), " ".join([os.devnull] * 3))


if __name__ == "__main__":
    unittest.main()
