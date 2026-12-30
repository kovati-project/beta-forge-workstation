#!/usr/bin/env python3
"""
Ingest documents into Qdrant via vLLM embeddings (vllm-embed, nomic-embed-text).
Supports: PDF, Markdown, TXT, HTML, code files

Usage:
  ingest-documents.py                                   the /data/documents/ directories
  ingest-documents.py FILE [FILE...] [--collection NAME]  these files (default: documents)

Needs requests and qdrant-client, plus pypdf for PDF files (see INSTALL_HINT).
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

Exit: 0 ok, 1 a service, package or collection is missing, a file was not ingested,
      the run was stopped, or none of the directories exists, 2 usage
Without FILEs, empty directories and files without text are ok, and so is a missing
directory while another one exists.
"""
import argparse
import bisect
import codecs
import io
import itertools
import json
import os
import re
import stat
import sys
import hashlib
import unicodedata
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Optional, Tuple

# A venv, not pip into the system Python: PEP 668 hosts refuse that (#291).
VENV = "~/.local/share/beta-forge/ingest-venv"
INSTALL_HINT = f"""  python3 -m venv {VENV}
  {VENV}/bin/pip install requests qdrant-client pypdf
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

def timed_out(e: Exception) -> bool:
    # qdrant-client wraps the error of the connection in its own.
    return "timeout" in type(getattr(e, "source", e)).__name__.lower()

class Run:
    """What the files of one run share."""

    def __init__(self):
        self.client = QdrantClient(url=QDRANT_URL, timeout=QDRANT_TIMEOUT)
        self.failures = 0  # embeddings failed in a row
        self.timeouts = 0  # requests to Qdrant in a row not answered in time
        self.skipped = 0  # entries a directory run did not read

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

def chunk_text(text: str) -> List[str]:
    """Split text into overlapping chunks."""
    words = text.split()
    chunks = []
    for i in range(0, len(words), CHUNK_SIZE - CHUNK_OVERLAP):
        chunk = " ".join(words[i:i + CHUNK_SIZE])
        if chunk.strip():
            chunks.extend(cap_chunk(chunk))
    return chunks

def cap_chunk(chunk: str) -> List[str]:
    """Cut a chunk longer than MAX_CHUNK_CHARS into overlapping pieces, at spaces if it can."""
    if len(unicodedata.normalize("NFD", chunk)) <= MAX_CHUNK_CHARS:
        return [chunk]
    # sizes[i]: length of chunk[:i] in NFD
    sizes = [0, *itertools.accumulate(len(unicodedata.normalize("NFD", c)) for c in chunk)]
    pieces = []
    start = 0
    while sizes[-1] - sizes[start] > MAX_CHUNK_CHARS:
        end = bisect.bisect_right(sizes, sizes[start] + MAX_CHUNK_CHARS) - 1
        # A space in the first half would make a short piece, or one that the overlap
        # starts again from the same place: cut the long word instead.
        half = bisect.bisect_left(sizes, sizes[start] + MAX_CHUNK_CHARS // 2)
        space = chunk.rfind(" ", half, end + 1)
        if space != -1:
            end = space
        pieces.append(chunk[start:end].strip())
        start = bisect.bisect_left(sizes, sizes[end] - CHAR_OVERLAP)
        space = chunk.find(" ", start - 1, end)  # begin the overlap with a whole word
        if space != -1:
            start = space + 1
    pieces.append(chunk[start:].strip())
    return pieces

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

def read_bytes(path: Path) -> bytes:
    """Content of a regular file. Opened once, without blocking, and then checked, so
    that a name which has meanwhile become a pipe or a device cannot hang the run."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise IngestError("not a regular file")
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

def pdf_text(data: bytes) -> str:
    """Text of a PDF, extracted with pypdf (optional dependency)."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise IngestError(f"pypdf is needed for PDF files. Install it with:\n{INSTALL_HINT}")
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)

def read_text(filepath: Path, source: Optional[Path] = None) -> str:
    """Text of a file (source: where filepath leads, if the caller has resolved it)."""
    data = read_bytes(source or filepath.resolve())
    suffix = filepath.suffix.lower()
    if suffix == ".pdf" or data.startswith(b"%PDF-"):
        text = pdf_text(data)
    elif suffix in HTML_SUFFIXES:
        text = html_text(decode(data, html=True))
    else:
        text = decode(data)
        if suffix in (".md", ".markdown"):
            text = DATA_URI.sub(r"\1", text)
    try:
        text.encode()
    except UnicodeEncodeError:  # half a surrogate pair, e.g. from a PDF's font table
        text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        print(f"  NOTE {shown(filepath)}: it holds invalid Unicode, stored as U+FFFD")
    return text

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
                 chunks: List[str]) -> Tuple[int, int]:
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
        try:
            embedding = get_embedding(chunk)
        except EmbedError as e:
            print(f"  ERROR embedding {name}, chunk {i + 1} of {len(chunks)}: {e}")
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
            "total_chunks": len(chunks),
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
        text = read_text(filepath, path)
    except IngestError as e:
        raise IngestError(f"{name}: {e}")
    except Exception as e:
        raise IngestError(f"reading {name}: {one_line(e) or type(e).__name__}")

    if not text.strip():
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

    chunks = chunk_text(text)
    stored, refused = store_chunks(run, collection, filepath, source, chunks)

    missing = len(chunks) - stored
    if missing:
        advice = "run again"
        if refused == missing:
            advice = "the embedding server refused the others, so running again will not help"
        if not stored:
            advice += "; any earlier version of it was left as it was"
        raise IngestError(
            f"{name}: only {stored} of {len(chunks)} chunks embedded; {advice}"
        )

    print(f"  ✓ {shown(filepath.name)}: {len(chunks)} chunks")
    return len(chunks)

def try_file(run: Run, filepath: Path, collection: str,
             root: Optional[Path] = None) -> Optional[int]:
    """ingest_file, but whatever is wrong with this file is reported and the run goes on.

    Returns the number of chunks, or None if the file failed."""
    try:
        return ingest_file(run, filepath, collection, root)
    except ServiceDown:
        raise
    except IngestError as e:
        print(f"  ERROR {e}")
    except Exception as e:
        print(f"  ERROR {shown(filepath)}: {type(e).__name__}: {one_line(e)}")
    return None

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
    args = ap.parse_args(argv)
    if args.collection and not args.files:
        ap.error("--collection needs at least one FILE")
    return args

def main(argv=None):
    """Main entry point."""
    args = parse_args(argv)
    # What the output's encoding cannot hold is written as an escape, not raised.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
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
    
    run = Run()
    try:
        if args.files:
            sys.exit(ingest_files(run, args.files, args.collection or "documents"))
        sys.exit(ingest_directories(run))
    except ServiceDown as e:
        print(f"\nERROR: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
