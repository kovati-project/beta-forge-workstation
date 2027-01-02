#!/usr/bin/env python3
"""
Ingest documents into Qdrant via vLLM embeddings (vllm-embed, nomic-embed-text).
Supports: PDF, Markdown, TXT, HTML, code files

Usage:
  ingest-documents.py                                   the /data/documents/ directories
  ingest-documents.py FILE [FILE...] [--collection NAME]  these files (default: documents)

Needs requests and qdrant-client, plus pypdf for PDF files and cryptography for
encrypted (AES) PDF files (see INSTALL_HINT).
Point IDs come from the file's path and the chunk number, so a re-run replaces a
file's chunks instead of adding copies of them. They are written in batches; of
the earlier version nothing stays once the first batch is in, also not under the
number of a chunk that could not be embedded. A file of which no chunk could be
embedded keeps its earlier version. After 5 failed embeddings in a row (refusals
of a text aside) a short test text is embedded; if that fails too, the run stops.
It also stops after 3 requests to Qdrant in a row that were not answered in time.
Text files must be UTF-8 (with or without BOM) or UTF-16 with a BOM; an HTML page
may name another charset (iso-8859-1 and us-ascii are read as windows-1252, as
browsers do). Other files are not ingested, and their earlier chunks stay.
Content starting with %PDF- is read as a PDF whatever the file's name.
Of HTML only the visible text is taken, and base64 data: URIs are cut out of
Markdown. A chunk too long for the model is cut into overlapping pieces.
Without FILEs, only regular files that resolve inside their directory are read,
and linked subfolders are not followed; what is passed over is listed.
A file larger than --max-file-mb, a PDF of more than --max-pages pages, or a text
of more than --max-chunks chunks is passed over with a SKIP line and keeps its
earlier version (0 turns a limit off). So is a file whose reading and chunking
take longer than --max-file-seconds: that work is done in a child process, which
is ended at the limit. The text is chunked as it is embedded, so memory stays a
few times the file's size.
Output is written line by line, also into a pipe or through ssh. If its reader goes
away (| head, a closed connection), it goes to stderr or is dropped, and the run
goes on; so it does after SIGHUP. Ctrl-C or SIGTERM stops the run with a short
summary of what was done; when stdout is no terminal, the summary goes to stderr
as well, since a reader such as | tee gets the same Ctrl-C.

Exit: 0 ok, 1 a service, package or collection is missing, a file was not ingested,
      the run was stopped, or none of the directories exists, 2 usage,
      130 Ctrl-C, 143 SIGTERM
Without FILEs, empty directories, files without text and files over a limit are ok,
and so is a missing directory while another one exists.
"""
import argparse
import bisect
import codecs
import contextlib
import ctypes
import io
import itertools
import json
import multiprocessing
import os
import re
import signal
import stat
import sys
import threading
import time
import hashlib
import unicodedata
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Tuple

# A venv, not pip into the system Python: PEP 668 hosts refuse that (#291).
VENV = "~/.local/share/beta-forge/ingest-venv"
INSTALL_HINT = f"""  python3 -m venv {VENV}
  {VENV}/bin/pip install requests qdrant-client pypdf cryptography
  {VENV}/bin/python scripts/ingest-documents.py"""

try:
    import requests
    from qdrant_client import QdrantClient
    from qdrant_client.models import (
        FieldCondition, Filter, FilterSelector, HasIdCondition, MatchValue, PointStruct,
    )
except ImportError:
    print("ERROR: Required packages not installed. Install with:")
    print(INSTALL_HINT)
    sys.exit(1)

# Configuration
# vllm-embed (docker/compose.inference.yml), OpenAI-compatible API
EMBED_URL = "http://localhost:8003/v1"
QDRANT_URL = "http://localhost:6333"
EMBED_MODEL = "nomic-embed-text"
QDRANT_TIMEOUT = 60  # seconds; the client's 5 are too few for a large write
# Points per write, counted as JSON. Qdrant refuses a request over 32 MiB.
BATCH_BYTES = 8 * 1024 * 1024
# Failed embeddings in a row, refusals of a text aside, after which PROBE_TEXT is
# tried; the run stops if that fails as well.
MAX_FAILURES = 5
PROBE_TEXT = "test"
# Requests to Qdrant in a row not answered in time, after which the run stops.
MAX_TIMEOUTS = 3
CHUNK_SIZE = 512
CHUNK_OVERLAP = 64
# Defaults of --max-file-mb, --max-pages, --max-chunks and --max-file-seconds. 5000
# chunks are about 2.3 million words, some 5000 requests to the embedding server.
# The seconds are for reading and chunking a file, not for embedding it.
MAX_FILE_MB = 100
MAX_PAGES = 2000
MAX_CHUNKS = 5000
MAX_FILE_SECONDS = 120
# The largest --max-file-seconds: a day. (A wait of more than 2147483 s is refused.)
MOST_FILE_SECONDS = 24 * 60 * 60
# The reading process ends itself this long after --max-file-seconds, in case the run
# could not end it (killed with SIGKILL, or out of memory).
CHILD_GRACE = 5
# Words can be any length (minified code, base64, Chinese), and vllm-embed answers
# HTTP 400 to more than --max-model-len 8192 tokens. Its BERT tokenizer makes at
# most one token per character of the NFD form, plus 2 of its own, so this many
# always fit. NFD, because it splits a Korean syllable into up to three.
MAX_CHUNK_CHARS = 8000
# The same share of a piece as CHUNK_OVERLAP is of a chunk.
CHAR_OVERLAP = MAX_CHUNK_CHARS * CHUNK_OVERLAP // CHUNK_SIZE
HTML_SUFFIXES = (".html", ".htm", ".xhtml")
# Codecs that Python knows but that no page is written in.
NOT_CHARSETS = {"base64", "bz2", "hex", "idna", "punycode", "quopri", "raw-unicode-escape",
                "rot-13", "undefined", "unicode-escape", "uu", "zlib"}
# Web names for windows-1252 that Python does not know.
WEB_1252 = {"iso88591", "x-cp1252"}
# A pasted image: no text, only chunk after chunk of noise.
DATA_URI = re.compile(r"(data:[-\w.+/;=]*;base64,)[A-Za-z0-9+/=]{256,}")
# Ingested when no FILE is named: (directory, collection, extensions).
# deploy-phase09.sh creates the directories.
DIRECTORIES = [
    ("/data/documents/research", "research", [".pdf", ".md", ".txt", ".html"]),
    ("/data/documents/code", "code", [".py", ".js", ".ts", ".go", ".md"]),
    ("/data/documents/security", "security", [".md", ".txt"]),
]

class EmbedError(Exception):
    """No embedding; refused: the server will not take the same request later either."""

    def __init__(self, message: str, refused: bool = False):
        super().__init__(message)
        self.refused = refused

class ServiceDown(Exception):
    """A service keeps failing: the run stops."""

class Stopped(BaseException):
    """SIGTERM: like Ctrl-C, not an error of a file."""

def raise_stop(signum: int):
    raise Stopped if signum == getattr(signal, "SIGTERM", None) else KeyboardInterrupt

class Signals:
    """Ctrl-C and SIGTERM, noted until the run stops on them. Raised in os.fork's
    callbacks or in a finalizer (of a process, a pipe or a connection), the exception
    is ignored and the run would go on; so while a reading process is started or ended
    they are only noted and raised afterwards, and check(), before each file and each
    chunk, raises one that was lost elsewhere."""

    def __init__(self):
        self.held = 0
        self.unacted: Optional[int] = None  # the signal, until the run stops on it

    def handler(self, signum, frame):
        self.unacted = self.unacted or signum
        if not self.held:
            raise_stop(signum)

    def check(self):
        if self.unacted and not self.held:
            raise_stop(self.unacted)

    @contextlib.contextmanager
    def hold(self):
        self.held += 1
        try:
            yield
        finally:
            self.held -= 1
            self.check()

SIGNALS = Signals()

def timed_out(e: Exception) -> bool:
    # qdrant-client wraps the error of the connection in its own.
    return "timeout" in type(getattr(e, "source", e)).__name__.lower()

class Run:
    """What the files of one run share."""

    def __init__(self, max_file_mb: int = MAX_FILE_MB, max_pages: int = MAX_PAGES,
                 max_chunks: int = MAX_CHUNKS, max_file_seconds: int = MAX_FILE_SECONDS):
        self.client = QdrantClient(url=QDRANT_URL, timeout=QDRANT_TIMEOUT)
        self.failures = 0  # embeddings failed in a row
        self.timeouts = 0  # requests to Qdrant in a row not answered in time
        self.skipped = 0  # entries a directory run did not read
        self.over_limit = 0  # files passed over for a limit
        self.max_file_mb, self.max_pages, self.max_chunks = max_file_mb, max_pages, max_chunks
        self.max_file_seconds = max_file_seconds
        # What a summary after Ctrl-C reports.
        self.done = self.chunks = self.failed = 0
        self.current: Optional[Path] = None  # the file being ingested

    def qdrant_failed(self, message: str, e: Exception):
        """Count a failed request to Qdrant; after MAX_TIMEOUTS timeouts in a row, stop.

        Only a write that goes through, or an error that is not a timeout, starts the
        count again: a Qdrant that still answers reads can leave every write waiting."""
        self.timeouts = self.timeouts + 1 if timed_out(e) else 0
        if self.timeouts >= MAX_TIMEOUTS:
            print(f"  ERROR {message}")
            raise ServiceDown(
                f"stopped: Qdrant did not answer in time {self.timeouts} times in a row. "
                f"Files not reached yet were not touched. Check Qdrant at {QDRANT_URL} "
                "and run again.")

def one_line(text) -> str:
    """A message from outside as one printable line of limited length."""
    line = "".join(c if c.isprintable() else " " for c in str(text))
    line = " ".join(line.split())
    return line if len(line) <= 300 else line[:297] + "..."

def shown(name) -> str:
    """A file name as printed: characters that would break the line or change how it
    is displayed are written as escapes."""
    return "".join(
        # The joiners hold emoji and some scripts together; Zs are the other spaces.
        c if c.isprintable() or c in "\u200c\u200d" or unicodedata.category(c) == "Zs"
        else ascii(c)[1:-1]
        for c in str(name)
    )

def server_message(resp) -> str:
    """What the embedding server said about an error."""
    try:
        body = resp.json()
        return body.get("error", body)["message"]
    except Exception:
        return resp.text

def get_embedding(text: str) -> List[float]:
    """Get embedding from vllm-embed."""
    try:
        resp = requests.post(
            f"{EMBED_URL}/embeddings",
            json={"model": EMBED_MODEL, "input": [text]},
            timeout=30
        )
        resp.raise_for_status()
        vector = resp.json()["data"][0]["embedding"]
        if not isinstance(vector, list) or not vector:
            raise ValueError("the server's answer holds no embedding")
        return vector
    except Exception as e:
        answer = getattr(e, "response", None)
        if answer is None:  # not reached, timed out, or an answer without a vector
            raise EmbedError(one_line(e))
        status = answer.status_code
        raise EmbedError(
            f"HTTP {status}: {one_line(server_message(answer))}",
            refused=status in (400, 413, 422),  # this text; 401 or 404 is the setup, which can be fixed
        )

SPACE = re.compile(r"\s")  # what str.split() splits at
WORDS_AT_ONCE = 256 * 1024  # characters split into words at a time

def iter_words(text: str) -> Iterator[List[str]]:
    """text.split() in parts, so that the words of a large text are never all held."""
    start = 0
    while start < len(text):
        space = SPACE.search(text, start + WORDS_AT_ONCE)
        end = space.end() if space else len(text)
        yield text[start:end].split()
        start = end

def iter_chunks(parts: Iterable[str]) -> Iterator[str]:
    """The overlapping chunks of the text that the parts (pages) make, joined by line
    breaks, one at a time: words[i:i + CHUNK_SIZE] for i = 0, step, 2 * step, ..."""
    step = CHUNK_SIZE - CHUNK_OVERLAP
    words: List[str] = []  # from the start of the next chunk on
    for part in parts:
        for more in iter_words(part):
            words += more
            i = 0
            while len(words) - i >= CHUNK_SIZE:
                yield from iter_pieces(" ".join(words[i:i + CHUNK_SIZE]))
                i += step
            del words[:i]
    for i in range(0, len(words), step):
        yield from iter_pieces(" ".join(words[i:i + CHUNK_SIZE]))

def chunk_text(text: str) -> List[str]:
    """Split text into overlapping chunks."""
    return list(iter_chunks([text]))

def iter_pieces(chunk: str) -> Iterator[str]:
    """A chunk longer than MAX_CHUNK_CHARS cut into overlapping pieces, at spaces if it can."""
    # Longer than that in characters, it is longer in NFD too.
    if (len(chunk) <= MAX_CHUNK_CHARS
            and len(unicodedata.normalize("NFD", chunk)) <= MAX_CHUNK_CHARS):
        yield chunk
        return
    start = 0
    while True:
        # A piece ends within MAX_CHUNK_CHARS characters (each is at least one in NFD),
        # so only the sizes of those and one more are needed, not one number for every
        # character of a long chunk. sizes[i]: length of chunk[base:base + i] in NFD.
        base = start
        window = chunk[base:base + MAX_CHUNK_CHARS + 1]
        if unicodedata.is_normalized("NFD", window):  # every character is one
            sizes = range(len(window) + 1)
        else:
            sizes = [0, *itertools.accumulate(len(unicodedata.normalize("NFD", c))
                                              for c in window)]
        if sizes[-1] <= MAX_CHUNK_CHARS:  # the rest fits (window holds all of it)
            yield chunk[start:].strip() if start else chunk
            return
        end = bisect.bisect_right(sizes, MAX_CHUNK_CHARS) - 1
        # A space in the first half would make a short piece, or one that the overlap
        # starts again from the same place: cut the long word instead.
        half = bisect.bisect_left(sizes, MAX_CHUNK_CHARS // 2)
        space = chunk.rfind(" ", base + half, base + end + 1)
        end = space - base if space != -1 else end
        yield chunk[start:base + end].strip()
        start = base + bisect.bisect_left(sizes, sizes[end] - CHAR_OVERLAP)
        space = chunk.find(" ", start - 1, base + end)  # begin the overlap with a whole word
        if space != -1:
            start = space + 1

def cap_chunk(chunk: str) -> List[str]:
    """Cut a chunk longer than MAX_CHUNK_CHARS into overlapping pieces, at spaces if it can."""
    return list(iter_pieces(chunk))

class VisibleText(HTMLParser):
    """Collects the text of a page without tags, scripts, styles and templates."""

    HIDDEN = {"script", "style", "template"}
    # Their text does not run into the text next to them, unlike that of <b> or <a>.
    BLOCKS = {
        "address", "article", "aside", "blockquote", "body", "br", "caption", "dd",
        "details", "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure",
        "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "head", "header", "hr",
        "li", "main", "nav", "ol", "option", "p", "pre", "section", "summary", "table",
        "tbody", "td", "tfoot", "th", "thead", "title", "tr", "ul",
    }

    def __init__(self):
        super().__init__()  # entities arrive decoded
        self.parts = []
        self.hidden = 0  # how many HIDDEN elements are open

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.HIDDEN:
            self.hidden = max(self.hidden - 1, 0)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

def html_text(markup: str) -> str:
    """The visible text of an HTML page."""
    parser = VisibleText()
    parser.feed(markup.lstrip("\ufeff"))
    parser.close()
    return "".join(parser.parts)

class IngestError(Exception):
    """A file that could not be ingested (completely)."""

class OverLimit(IngestError):
    """A file over --max-file-mb, --max-pages, --max-chunks or --max-file-seconds: passed
    over, not read on."""

def read_bytes(path: Path, max_mb: int = 0) -> bytes:
    """Content of a regular file. Opened once, without blocking, and then checked, so
    that a name which has meanwhile become a pipe or a device cannot hang the run."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise IngestError("not a regular file")
        if max_mb and info.st_size > max_mb * 1024 * 1024:
            raise OverLimit(f"{info.st_size / 1024 / 1024:.1f} MB, more than --max-file-mb "
                            f"{max_mb}")
        os.set_blocking(fd, True)
        with open(fd, "rb", closefd=False) as f:
            return f.read()
    finally:
        os.close(fd)

class DeclaredCharset(HTMLParser):
    """The charset a page says it is written in: a <meta> tag or the XML declaration."""

    name = None

    def handle_starttag(self, tag, attrs):
        if tag != "meta" or self.name:
            return
        attrs = {key: value or "" for key, value in attrs}
        self.name = attrs.get("charset", "").strip()
        if not self.name and attrs.get("http-equiv", "").lower() == "content-type":
            self.find("charset", attrs.get("content", ""))

    def handle_pi(self, data):
        if data.startswith("xml ") and not self.name:
            self.find("encoding", data)

    def find(self, key: str, text: str):
        match = re.search(key + r"""\s*=\s*["']?([^\s"';?]+)""", text, re.IGNORECASE)
        self.name = match[1] if match else None

def declared_charset(data: bytes) -> Optional[str]:
    """The charset to read an HTML page in, if its start names one."""
    finder = DeclaredCharset()
    finder.feed(data[:4096].decode("latin-1"))
    if not finder.name:
        return None
    try:
        codec = codecs.lookup(finder.name).name
    except LookupError:
        codec = "cp1252" if finder.name.lower() in WEB_1252 else None
    if codec is None or codec in NOT_CHARSETS:
        if data.isascii():  # reads the same without its label
            return None
        raise IngestError(f"unknown charset {one_line(finder.name)}; "
                          "convert it to UTF-8, e.g. with iconv")
    if codec in ("iso8859-1", "ascii", "cp1252"):
        return "windows-1252"  # what browsers read all of these as
    # A tag that could be read byte by byte is not in a UTF-16 or UTF-32 page.
    return None if codec.startswith(("utf-16", "utf-32")) else finder.name

def is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True

def decode(data: bytes, html: bool = False) -> str:
    """The text of a file. Refused rather than read with bytes left out or misread."""
    binary = ("binary file, or UTF-16 without a byte order mark (it holds NUL characters); "
              "only text and PDF files are ingested")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        charset = "utf-16"
    elif b"\0" in data:
        raise IngestError(binary)
    else:
        charset = "utf-8-sig"
        # Pages saved as UTF-8 often still name an older charset: those are read as UTF-8.
        # Pure ASCII does not tell (ISO-2022-JP is ASCII), so there the page's name counts.
        if html and not data.startswith(codecs.BOM_UTF8) and (data.isascii() or not is_utf8(data)):
            charset = declared_charset(data) or charset
    try:
        text = data.decode(charset)
    except UnicodeError as e:
        kind = "UTF-8" if charset == "utf-8-sig" else one_line(charset)
        where = f" (byte {e.start})" if isinstance(e, UnicodeDecodeError) else ""
        raise IngestError(f"not {kind} text{where}; convert it, e.g. with iconv")
    if "\0" in text:
        raise IngestError(binary)
    return text

def pdf_pages(data: bytes, max_pages: int = 0) -> Iterator[str]:
    """Text of a PDF page by page, extracted with pypdf (optional dependency)."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise IngestError(f"pypdf is needed for PDF files. Install it with:\n{INSTALL_HINT}")
    try:
        pages = PdfReader(io.BytesIO(data)).pages
        if max_pages and len(pages) > max_pages:
            raise OverLimit(f"{len(pages)} pages, more than --max-pages {max_pages}")
        for page in pages:
            yield page.extract_text() or ""
    except IngestError:
        raise
    except Exception as e:
        # pypdf decrypts AES only with the cryptography package; an encryption that
        # only sets permissions opens without a password, but needs it all the same.
        if "cryptography" in str(e):
            raise IngestError("the PDF is encrypted (AES), and reading it needs the "
                              f"cryptography package. Install it with:\n{INSTALL_HINT}")
        if type(e).__name__ == "FileNotDecryptedError":
            raise IngestError("the PDF needs a password to open; ingest a copy without one")
        raise

def pdf_text(data: bytes) -> str:
    """Text of a PDF, extracted with pypdf (optional dependency)."""
    return "\n".join(pdf_pages(data))

def valid_unicode(parts: Iterable[str], filepath: Path) -> Iterator[str]:
    """The parts, with half a surrogate pair (e.g. from a PDF's font table) as U+FFFD."""
    noted = False
    for text in parts:
        try:
            text.encode()
        except UnicodeEncodeError:
            text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
            if not noted:
                print(f"  NOTE {shown(filepath)}: it holds invalid Unicode, stored as U+FFFD")
                noted = True
        yield text

def read_parts(filepath: Path, source: Optional[Path] = None,
               max_file_mb: int = 0, max_pages: int = 0) -> Iterator[str]:
    """Text of a file: one part, or for a PDF one per page, read as they are asked for
    (source: where filepath leads, if the caller has resolved it)."""
    data = read_bytes(source or filepath.resolve(), max_file_mb)
    suffix = filepath.suffix.lower()
    if suffix == ".pdf" or data.startswith(b"%PDF-"):
        return valid_unicode(pdf_pages(data, max_pages), filepath)
    if suffix in HTML_SUFFIXES:
        text = html_text(decode(data, html=True))
    else:
        text = decode(data)
        if suffix in (".md", ".markdown"):
            text = DATA_URI.sub(r"\1", text)
    return valid_unicode([text], filepath)

def read_text(filepath: Path, source: Optional[Path] = None) -> str:
    """Text of a file (source: where filepath leads, if the caller has resolved it)."""
    return "\n".join(read_parts(filepath, source))

class ReadError(Exception):
    """Any other error of the child process that read a file, by its message."""

def read_chunked(run: Run, filepath: Path, source: Path) -> Tuple[List[str], int]:
    """The parts of a file's text and how many chunks they make, read in a child process
    that is ended after run.max_file_seconds (0: read here, without a time limit)."""
    limits = (run.max_file_mb, run.max_pages, run.max_chunks)
    if not run.max_file_seconds:
        return count_chunks(filepath, source, *limits)
    # fork on Linux: the child needs nothing sent to it, and the script need not be
    # importable by name. Elsewhere (Windows; macOS, where fork is not safe) the child
    # starts anew and runs the script again.
    context = multiprocessing.get_context("fork" if sys.platform == "linux" else "spawn")
    receive, send = context.Pipe(duplex=False)
    child = context.Process(target=read_in_child, args=(
        receive, send, os.getpid(), run.max_file_seconds, filepath, source, limits))
    exitcode = None
    try:
        with SIGNALS.hold():
            child.start()
            send.close()  # now only the child holds it: if the child ends, the pipe does too
        # Waits for the start of the answer; the rest comes from a child that is done.
        if not receive.poll(run.max_file_seconds):
            raise OverLimit(f"took longer than {run.max_file_seconds} s, the limit of "
                            "--max-file-seconds")
        try:
            output, errors, (kind, *result) = receive.recv()
        except EOFError:
            kind, result, output, errors = "ended", [], "", ""
    finally:
        with SIGNALS.hold():
            receive.close()
            if child.pid is not None:
                if child.is_alive():
                    child.kill()
                child.join()
                exitcode = child.exitcode
            # Their finalizers run now, not at some later moment of the run.
            child.close()
            del child, receive, send
    sys.stdout.write(output)  # its NOTE lines
    if errors and sys.stderr:  # warnings, e.g. of pypdf about a part it could not read
        try:
            sys.stderr.write(errors)
            sys.stderr.flush()
        except (OSError, ValueError):  # its reader went away: the file is stored all the same
            try:  # and what is left in the buffer can be written without error
                null = os.open(os.devnull, os.O_WRONLY)
                os.dup2(null, sys.stderr.fileno())
                os.close(null)
            except (OSError, ValueError):
                pass
    if kind == "ok":
        parts, count = result
        return parts, count
    if kind == "ended":
        raise IngestError(f"the process reading it ended without an answer (exit code "
                          f"{exitcode})")
    raise {"over": OverLimit, "ingest": IngestError, "error": ReadError}[kind](*result)

def end_with(parent: int, seconds: int):
    """Make sure the reading process ends: with the run (Linux), and seconds after it
    started, also if the run is gone or cannot end it."""
    if sys.platform == "linux":
        try:
            ctypes.CDLL(None).prctl(1, int(signal.SIGKILL))  # PR_SET_PDEATHSIG
        except (OSError, AttributeError):
            pass
        if os.getppid() != parent:  # the run ended before that
            os._exit(1)
    if hasattr(signal, "alarm"):  # ends the process even inside a long call
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.alarm(seconds)
    else:
        def end():
            time.sleep(seconds)
            os._exit(1)

        threading.Thread(target=end, daemon=True).start()

def read_in_child(receive, send, parent: int, seconds: int, filepath: Path, source: Path,
                  limits: Tuple[int, int, int]):
    """read_chunked's child process: sends (its output, its errors and warnings,
    ("ok", parts, count)), or the kind and message of the error."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the run; it ends this
    set_signal("SIGTERM", signal.SIG_DFL)
    # Held, a write to a pipe that nobody reads any more would wait for good.
    receive.close()
    end_with(parent, seconds + CHILD_GRACE)
    # Not the run's output: a reader such as | tee waits until every writer is gone.
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.close(null)
    sys.stdout, sys.stderr = output, errors = io.StringIO(), io.StringIO()
    try:
        result = ("ok", *count_chunks(filepath, source, *limits))
    except OverLimit as e:
        result = ("over", str(e))
    except IngestError as e:
        result = ("ingest", str(e))
    except Exception as e:
        result = ("error", one_line(e) or type(e).__name__)
    send.send((output.getvalue(), errors.getvalue(), result))
    send.close()

def count_chunks(filepath: Path, source: Path, max_file_mb: int = 0, max_pages: int = 0,
                 max_chunks: int = 0) -> Tuple[List[str], int]:
    """The parts of a file's text and how many chunks they make. A PDF is read only
    until it is found to make more than max_chunks."""
    parts = []

    def kept(texts):
        for text in texts:
            parts.append(text)
            yield text

    count = 0
    for _ in iter_chunks(kept(read_parts(filepath, source, max_file_mb, max_pages))):
        count += 1
        if max_chunks and count > max_chunks:
            raise OverLimit(f"more than {max_chunks} chunks, the limit of --max-chunks")
    return parts, count

def point_id(source: str, chunk_index: int) -> str:
    """Same file and chunk number, same ID: a re-run overwrites the point."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source}#{chunk_index}"))

def delete_chunks(client, collection: str, source: str, keep: Optional[List[str]] = None):
    """Delete this source's points, all but the IDs in keep."""
    client.delete(
        collection_name=collection,
        points_selector=FilterSelector(filter=Filter(
            must=[FieldCondition(key="source", match=MatchValue(value=source))],
            must_not=[HasIdCondition(has_id=keep)] if keep else None,
        )),
    )

def write_error(name: str, e: Exception) -> str:
    """What to say about a failed request that changes the collection."""
    if timed_out(e):
        return (f"writing {name} to Qdrant: no answer within {QDRANT_TIMEOUT} s, "
                "so it is not known whether it was stored; run again")
    return f"writing {name} to Qdrant: {one_line(e)}"

def store_chunks(run: Run, collection: str, filepath: Path, source: str,
                 chunks: Iterable[str], total: int) -> Tuple[int, int]:
    """Embed the chunks and write them batch by batch; returns (stored, refused).

    Order of the requests: the first batch is written, then every other point of the
    file is deleted, then the next batches are written. So a file of which nothing can
    be embedded or written keeps its earlier version, and old text stays next to new
    only if the run is cut off between the first two requests. A later run of the whole
    file puts right whatever an interrupted one left.
    """
    name = shown(filepath)
    batch, size, stored, refused = [], 0, 0, 0

    def write():
        nonlocal stored
        left = f"{stored} chunks of the new version are stored" if stored else ""
        try:
            run.client.upsert(collection_name=collection, points=batch)
            if not stored:
                left = "new chunks are stored, old ones may be left"
                delete_chunks(run.client, collection, source, keep=[p.id for p in batch])
        except Exception as e:
            message = write_error(name, e) + (f" ({left}; run again)" if left else "")
            run.qdrant_failed(message, e)
            raise IngestError(message)
        run.timeouts = 0
        stored += len(batch)

    for i, chunk in enumerate(chunks):
        SIGNALS.check()
        try:
            embedding = get_embedding(chunk)
        except EmbedError as e:
            print(f"  ERROR embedding {name}, chunk {i + 1} of {total}: {e}")
            refused += e.refused
            run.failures = 0 if e.refused else run.failures + 1
            if run.failures < MAX_FAILURES:
                continue
            # Tell a server that is down from one that fails on the texts of this file.
            try:
                get_embedding(PROBE_TEXT)
            except EmbedError:
                pass
            else:
                run.failures = 0
                continue
            # With nothing written yet, the earlier version is better left whole.
            if stored and batch:
                try:
                    write()
                except IngestError as e:  # the run stops all the same
                    print(f"  ERROR {e}")
            fate = (f"{stored} chunks of its new version are stored, the earlier one is removed"
                    if stored else "its earlier version, if any, was left as it was")
            raise ServiceDown(
                f"stopped: {run.failures} embeddings in a row failed, the last in {name} "
                f"({fate}), and so did a short test. Files after it were not touched. "
                f"Check the embedding server at {EMBED_URL} and run again.")
        run.failures = 0

        payload = {
            "text": chunk,
            "source": source,
            "filename": filepath.name,
            "chunk_index": i,
            "total_chunks": total,
            "hash": hashlib.md5(chunk.encode()).hexdigest()
        }
        batch.append(PointStruct(id=point_id(source, i), vector=embedding, payload=payload))
        # No shorter than what is sent: spaces after separators, escapes for non-ASCII.
        size += len(json.dumps([embedding, payload]))
        if size >= BATCH_BYTES:
            write()
            batch, size = [], 0

    if batch:
        write()
    return stored, refused

def ingest_file(run: Run, filepath: Path, collection: str, root: Optional[Path] = None) -> int:
    """Ingest one file into Qdrant; returns the number of chunks (0: no text).

    root: the file must resolve to a place inside this folder."""
    name = shown(filepath)
    try:
        # Absolute, so the IDs do not depend on the directory the script is run from.
        path = filepath.resolve()  # RuntimeError on a symlink loop
        if root and not path.is_relative_to(root):
            raise IngestError(f"leads outside {shown(root)}")
        source = str(path)
        try:
            (source + filepath.name).encode()
        except UnicodeEncodeError:
            raise IngestError("the path is not valid UTF-8, which Qdrant cannot store; rename it")
        parts, total = read_chunked(run, filepath, path)
    except OverLimit as e:
        raise OverLimit(f"{name}: {e}")
    except IngestError as e:
        raise IngestError(f"{name}: {e}")
    except Exception as e:
        raise IngestError(f"reading {name}: {one_line(e) or type(e).__name__}")

    if not total:
        # Read fine, so the file really has no text now: its old chunks are stale.
        try:
            delete_chunks(run.client, collection, source)
        except Exception as e:
            message = write_error(name, e)
            run.qdrant_failed(message, e)
            raise IngestError(message)
        run.timeouts = 0
        print(f"  SKIP no text in: {name} (any earlier chunks of it removed from '{collection}')")
        return 0

    stored, refused = store_chunks(run, collection, filepath, source, iter_chunks(parts), total)

    missing = total - stored
    if missing:
        advice = "run again"
        if refused == missing:
            advice = "the embedding server refused the others, so running again will not help"
        if not stored:
            advice += "; any earlier version of it was left as it was"
        raise IngestError(
            f"{name}: only {stored} of {total} chunks embedded; {advice}"
        )

    print(f"  ✓ {shown(filepath.name)}: {total} chunks")
    return total

def try_file(run: Run, filepath: Path, collection: str,
             root: Optional[Path] = None) -> Optional[int]:
    """ingest_file, but whatever is wrong with this file is reported and the run goes on.

    Returns the number of chunks (0 also for a file over a limit), or None if the
    file failed."""
    SIGNALS.check()  # a stop that was lost
    run.current = filepath  # left set if the run is stopped: the summary names it
    count = None
    try:
        count = ingest_file(run, filepath, collection, root)
    except ServiceDown:
        raise
    except OverLimit as e:
        print(f"  SKIP {e}; not read on, any earlier version of it was left as it was "
              "(a larger limit, or 0 for none, ingests it)")
        run.over_limit += 1
        run.current = None
        return 0
    except IngestError as e:
        print(f"  ERROR {e}")
    except Exception as e:
        print(f"  ERROR {shown(filepath)}: {type(e).__name__}: {one_line(e)}")
    run.current = None
    if count is None:
        run.failed += 1
    elif count:
        run.done += 1
        run.chunks += count
    return count

def skip_reason(filepath: Path, root: Path) -> Optional[str]:
    """Why a directory run passes over this entry, if it does."""
    try:
        target = filepath.resolve()
        if not target.is_relative_to(root):
            return "link that leads outside the folder"
        if not stat.S_ISREG(target.stat().st_mode):
            return "not a regular file (pipe, socket or device)"
    except (OSError, RuntimeError):
        pass  # cannot be looked at: reading it says why, and counts as failed
    return None

def collection_problem(run: Run, collection: str) -> Optional[str]:
    """Why nothing can be stored in this collection, if so."""
    try:
        if run.client.collection_exists(collection):
            return None
    except Exception as e:
        message = f"cannot look up the collection '{collection}' in Qdrant: {one_line(e)}"
        run.qdrant_failed(message, e)
        return message
    return (f"Qdrant has no collection '{collection}'. Create the standard ones with "
            "python3 scripts/setup-qdrant.py, or check the name.")

def ingest_directory(run: Run, directory: str, collection: str,
                     extensions: List[str]) -> Tuple[int, int]:
    """Ingest all matching files; returns (chunks, files and folders that failed)."""
    dir_path = Path(directory)
    
    if not dir_path.exists():
        print(f"SKIP directory not found: {directory}")
        return 0, 0
    if not dir_path.is_dir():
        print(f"ERROR not a directory: {directory}")
        return 0, 1
    
    total = 0
    print(f"\nIngesting from: {directory}")
    print(f"Collection: {collection}")
    print(f"Extensions: {extensions}\n")
    problem = collection_problem(run, collection)
    if problem:
        print(f"  ERROR {problem}")
        return 0, 1
    
    # One walk: it does not follow linked folders, and tells what it could not list.
    unlisted, linked, found = [], [], []
    for folder, dirs, files in os.walk(dir_path, onerror=unlisted.append):
        linked += [Path(folder, d) for d in dirs if os.path.islink(os.path.join(folder, d))]
        found += [Path(folder, f) for f in files]
    for e in unlisted:
        print(f"  ERROR reading {shown(e.filename)}: {e.strerror}")
    failed = len(unlisted)
    for folder in sorted(linked):
        print(f"  SKIP linked folder, not followed: {shown(folder)}")
    run.skipped += len(linked)

    root = dir_path.resolve()
    # Compared in lower case, so that REPORT.PDF is not passed over.
    wanted = tuple(ext.lower() for ext in extensions)
    for filepath in sorted(found):
        if not filepath.name.lower().endswith(wanted):
            continue
        why = skip_reason(filepath, root)
        if why:
            print(f"  SKIP {why}: {shown(filepath)}")
            run.skipped += 1
            continue
        count = try_file(run, filepath, collection, root)
        if count is None:
            failed += 1
        else:
            total += count
    
    if total > 0:
        print(f"\n✓ Total: {total} chunks ingested into '{collection}'")
    else:
        print("\n⊘ No documents ingested")
    
    return total, failed

def ingest_directories(run: Run) -> int:
    """Ingest DIRECTORIES; returns the exit status."""
    if not any(Path(directory).exists() for directory, _, _ in DIRECTORIES):
        print("ERROR: none of these directories exists (scripts/deploy-phase09.sh creates them):")
        for directory, _, _ in DIRECTORIES:
            print(f"  {directory}")
        return 1

    total = failed = 0
    for directory, collection, extensions in DIRECTORIES:
        chunks, errors = ingest_directory(run, directory, collection, extensions)
        total += chunks
        failed += errors

    print("\n=== Summary ===")
    print(f"Total documents ingested: {total} chunks")
    if run.skipped:
        print(f"Skipped without reading: {run.skipped} (links leading outside, linked folders, "
              "pipes or devices; see the SKIP lines above)")
    if run.over_limit:
        print(f"Skipped for a limit: {run.over_limit} (see the SKIP lines above)")
    if failed:
        print(f"ERROR: {failed} file(s) or folder(s) not ingested, see above")
        return 1
    print("\nNext steps:")
    print("  Open WebUI needs no Qdrant setting: docker/compose.webui.yml points it at")
    print("  http://qdrant:6333. It does not read the collections filled here. To chat with")
    print("  documents, add them to a knowledge base (Workspace → Knowledge) and use # in a chat.")
    return 0

def ingest_files(run: Run, files: List[str], collection: str) -> int:
    """Ingest the named files; returns the exit status."""
    total = 0
    failed = 0
    print(f"Collection: {collection}\n")
    problem = collection_problem(run, collection)
    if problem:
        print(f"ERROR: {problem}")
        return 1
    for name in files:
        count = try_file(run, Path(name), collection) or 0
        total += count
        failed += count == 0

    print(f"\nTotal: {total} chunks ingested into '{collection}'")
    if failed:
        print(f"ERROR: {failed} of {len(files)} file(s) not ingested")
    return 1 if failed else 0

def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Chunk and embed documents (PDF, and UTF-8 or UTF-16 text) into Qdrant.")
    ap.add_argument("files", nargs="*", metavar="FILE",
                    help="files to ingest; none: the /data/documents/ directories")
    ap.add_argument("--collection",
                    help="collection for the FILEs (default: documents)")

    def limit(text):
        value = int(text)
        if value < 0:
            raise ValueError
        return value

    limit.__name__ = "number"  # what argparse calls a value it cannot read

    def seconds(text):
        value = limit(text)
        if value > MOST_FILE_SECONDS:
            raise argparse.ArgumentTypeError(
                f"at most {MOST_FILE_SECONDS} (a day); 0 for no limit")
        return value

    seconds.__name__ = "number"
    ap.add_argument("--max-file-mb", type=limit, default=MAX_FILE_MB, metavar="N",
                    help=f"pass over larger files (default {MAX_FILE_MB}; 0: no limit)")
    ap.add_argument("--max-pages", type=limit, default=MAX_PAGES, metavar="N",
                    help=f"pass over PDFs of more pages (default {MAX_PAGES}; 0: no limit)")
    ap.add_argument("--max-chunks", type=limit, default=MAX_CHUNKS, metavar="N",
                    help=f"pass over files of more chunks (default {MAX_CHUNKS}; 0: no limit)")
    ap.add_argument("--max-file-seconds", type=seconds, default=MAX_FILE_SECONDS, metavar="N",
                    help="pass over files whose reading and chunking take longer "
                         f"(default {MAX_FILE_SECONDS}, at most {MOST_FILE_SECONDS}; "
                         "0: no limit)")
    args = ap.parse_args(argv)
    if args.collection and not args.files:
        ap.error("--collection needs at least one FILE")
    return args

def stopped_summary(run: Optional[Run], why: str):
    """What a run that was stopped from outside had done."""
    print(f"\n=== Stopped by {why} ===")
    if run is None:
        print("Nothing was ingested.")
        return
    if run.current is not None:
        print(f"While ingesting {shown(run.current)}: it may be stored only in part, or with "
              "part of its earlier version, until you run it again.")
    print(f"Before that: {run.done} file(s) ingested ({run.chunks} chunks), "
          f"{run.failed} failed, {run.skipped + run.over_limit} skipped.")
    print("Files not reached yet were not touched. Run the same command again to finish.")

class Output:
    """stdout that a reader who went away (`| head`, a closed ssh connection, a `| tee`
    stopped by Ctrl-C) cannot stop: the lines then go to stderr, and once that fails
    too, nowhere. The files are ingested all the same.

    copy: also write to stderr while stdout is still used (the summary of a stop)."""

    def __init__(self, stream, fallback):
        self.stream = stream
        self.streams = [stream, fallback]
        self.line = ""  # written since the last line end: a stream given up may have lost it
        self.copy = False

    def write(self, text: str) -> int:
        self.send(text, lambda stream, lost: stream.write(lost + text))  # flushed at "\n"
        if self.copy and len(self.streams) == 2:
            try:
                self.streams[1].write(text)
            except (OSError, ValueError):
                pass
        end = text.rfind("\n")
        self.line = text[end + 1:] if end != -1 else self.line + text
        return len(text)

    def flush(self):
        self.send("", lambda stream, lost: (stream.write(lost), stream.flush()))

    def send(self, text: str, action):
        """action(stream, lost) on the first stream that takes it. lost is the start of
        the line in a stream that failed: what print wrote before the line end, which
        is still in its buffer, so that the next stream gets the whole line."""
        lost = ""
        while self.streams:
            try:
                return action(self.streams[0], lost)
            except (OSError, ValueError):
                self.drop()
                lost = "" if self.copy else self.line  # a copy has it already

    def drop(self):
        """Give up the first stream. Its descriptor is pointed at the null device, so
        that what is left in its buffer, now or at exit, can be written without error."""
        stream = self.streams.pop(0)
        try:
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, stream.fileno())
            os.close(null)
        except (OSError, ValueError):
            pass

    def __getattr__(self, name):  # encoding and the like
        return getattr(self.stream, name)

def summary_copy_wanted(stdout, stderr) -> bool:
    """Whether a stop's summary goes to stderr as well: when stdout is no terminal. A
    reader such as `| tee` or `| cat` gets the same Ctrl-C and is mostly gone before it
    has passed the summary on; stderr then still reaches the terminal. Not when both
    are the same file or pipe (2>&1), which would show it twice."""
    try:
        if stdout.isatty():
            return False
        out, err = os.fstat(stdout.fileno()), os.fstat(stderr.fileno())
    except (OSError, ValueError, AttributeError):
        return False
    return (out.st_dev, out.st_ino) != (err.st_dev, err.st_ino)

def set_signal(name: str, handler):
    """signal.signal for a signal this system may lack; returns the old handler or None."""
    sig = getattr(signal, name, None)
    try:
        return None if sig is None else (sig, signal.signal(sig, handler))
    except ValueError:  # not the main thread
        return None

def main(argv=None):
    """Main entry point."""
    args = parse_args(argv)
    stdout = sys.stdout
    # What the output's encoding cannot hold is written as an escape, not raised. Line
    # by line, so that a pipe or ssh shows progress, and a stop loses nothing printed.
    if hasattr(stdout, "reconfigure"):
        stdout.reconfigure(errors="backslashreplace", line_buffering=True)
        sys.stdout = Output(stdout, sys.stderr)

    SIGNALS.unacted = None
    # A run started with Ctrl-C ignored (a background job of a script) keeps it so.
    old = [None if signal.getsignal(signal.SIGINT) == signal.SIG_IGN
           else set_signal("SIGINT", SIGNALS.handler),
           set_signal("SIGTERM", SIGNALS.handler),
           # A closed pipe is an error of a write (Output), not the end of the run; nor
           # is the end of the terminal session (ssh -t) that the run was started from.
           set_signal("SIGPIPE", signal.SIG_IGN),
           set_signal("SIGHUP", signal.SIG_IGN)]
    runs: List[Run] = []  # the run, once the services have answered
    try:
        ingest(args, runs)
    except (KeyboardInterrupt, Stopped) as e:
        why, status = ("SIGTERM", 143) if isinstance(e, Stopped) else ("Ctrl-C", 130)
        # A second Ctrl-C does not cut the summary short.
        old_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            if isinstance(sys.stdout, Output):
                sys.stdout.copy = summary_copy_wanted(stdout, sys.stderr)
            stopped_summary(runs[0] if runs else None, why)
        finally:
            signal.signal(signal.SIGINT, old_int)
        sys.exit(status)
    finally:
        for sig, handler in filter(None, old):
            signal.signal(sig, handler)
        sys.stdout = stdout

def ingest(args, runs: List[Run]):
    """Check the services and ingest; exits with the status."""
    print("=== Document Ingestion to Qdrant ===\n")
    
    # Verify the embedding server is available
    try:
        resp = requests.get(f"{EMBED_URL}/models", timeout=5)
        resp.raise_for_status()
    except Exception as e:
        print(f"ERROR: embedding server not available at {EMBED_URL}")
        print(f"  {e}")
        print("Start it with: docker compose -f docker/compose.inference.yml up -d vllm-embed")
        sys.exit(1)
    
    # Verify Qdrant is available
    try:
        resp = requests.get(f"{QDRANT_URL}/collections", timeout=5)
        resp.raise_for_status()
    except Exception as e:
        print(f"ERROR: Qdrant not available at {QDRANT_URL}")
        print(f"  {e}")
        print("Start Qdrant with: docker compose -f docker/compose.storage.yml up -d qdrant")
        sys.exit(1)
    
    print("✓ Embedding server available")
    print("✓ Qdrant available\n")
    
    run = Run(args.max_file_mb, args.max_pages, args.max_chunks, args.max_file_seconds)
    runs.append(run)
    try:
        if args.files:
            sys.exit(ingest_files(run, args.files, args.collection or "documents"))
        sys.exit(ingest_directories(run))
    except ServiceDown as e:
        print(f"\nERROR: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
