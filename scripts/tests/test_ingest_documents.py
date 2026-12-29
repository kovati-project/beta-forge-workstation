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
import re
import sys
import tempfile
import types
import unicodedata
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


if __name__ == "__main__":
    unittest.main()
