#!/usr/bin/env python3
"""
Ingest documents into Qdrant via vLLM embeddings (vllm-embed, nomic-embed-text).
Supports: PDF, Markdown, TXT, HTML, code files

Usage:
  ingest-documents.py                                   the /data/documents/ directories
  ingest-documents.py FILE [FILE...] [--collection NAME]  these files (default: documents)

Needs requests and qdrant-client, plus pypdf for PDF files (see INSTALL_HINT).
Point IDs come from the file's path and the chunk number, so a re-run replaces a
file's chunks instead of adding copies of them.
Of HTML only the visible text is taken, and base64 data: URIs are cut out of
Markdown. A chunk too long for the model is cut into overlapping pieces.

Exit: 0 ok, 1 a service or package is missing, a file was not ingested, or none of
      the directories exists, 2 usage
Without FILEs, empty directories and files without text are ok, and so is a missing
directory while another one exists.
"""
import argparse
import bisect
import itertools
import os
import re
import sys
import hashlib
import unicodedata
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Tuple

# A venv, not pip into the system Python: PEP 668 hosts refuse that (#291).
VENV = "~/.local/share/beta-forge/ingest-venv"
INSTALL_HINT = f"""  python3 -m venv {VENV}
  {VENV}/bin/pip install requests qdrant-client pypdf
  {VENV}/bin/python scripts/ingest-documents.py"""

try:
    import requests
    from qdrant_client import QdrantClient
    from qdrant_client.models import (
        FieldCondition, Filter, FilterSelector, MatchValue, PointStruct, Range,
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
CHUNK_SIZE = 512
CHUNK_OVERLAP = 64
# Words can be any length (minified code, base64, Chinese), and vllm-embed answers
# HTTP 400 to more than --max-model-len 8192 tokens. Its BERT tokenizer makes at
# most one token per character of the NFD form, plus 2 of its own, so this many
# always fit. NFD, because it splits a Korean syllable into up to three.
MAX_CHUNK_CHARS = 8000
# The same share of a piece as CHUNK_OVERLAP is of a chunk.
CHAR_OVERLAP = MAX_CHUNK_CHARS * CHUNK_OVERLAP // CHUNK_SIZE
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

def one_line(text) -> str:
    """A message from outside as one printable line of limited length."""
    line = "".join(c if c.isprintable() else " " for c in str(text))
    line = " ".join(line.split())
    return line if len(line) <= 300 else line[:297] + "..."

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
        return resp.json()["data"][0]["embedding"]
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

def read_text(filepath: Path) -> str:
    """Text of a file; PDFs are extracted with pypdf (optional dependency)."""
    suffix = filepath.suffix.lower()
    if suffix != ".pdf":
        text = filepath.read_text(encoding="utf-8", errors="ignore")
        if suffix in (".html", ".htm", ".xhtml"):
            return html_text(text)
        if suffix in (".md", ".markdown"):
            return DATA_URI.sub(r"\1", text)
        return text
    try:
        from pypdf import PdfReader
    except ImportError:
        raise IngestError(f"pypdf is needed for PDF files. Install it with:\n{INSTALL_HINT}")
    return "\n".join(page.extract_text() or "" for page in PdfReader(filepath).pages)

def point_id(source: str, chunk_index: int) -> str:
    """Same file and chunk number, same ID: a re-run overwrites the point."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source}#{chunk_index}"))

def delete_chunks(client, collection: str, source: str, first_index: int = 0):
    """Delete this source's points from chunk number first_index on."""
    client.delete(
        collection_name=collection,
        points_selector=FilterSelector(filter=Filter(must=[
            FieldCondition(key="source", match=MatchValue(value=source)),
            FieldCondition(key="chunk_index", range=Range(gte=first_index)),
        ])),
    )

def ingest_file(filepath: Path, collection: str) -> int:
    """Ingest one file into Qdrant; returns the number of chunks (0: no text)."""
    client = QdrantClient(url=QDRANT_URL)
    try:
        # Absolute, so the IDs do not depend on the directory the script is run from.
        source = str(filepath.resolve())  # RuntimeError on a symlink loop
        text = read_text(filepath)
    except IngestError:
        raise
    except Exception as e:
        raise IngestError(f"reading {filepath}: {e}")

    if not text.strip():
        # Read fine, so the file really has no text now: its old chunks are stale.
        try:
            delete_chunks(client, collection, source)
        except Exception as e:
            raise IngestError(f"writing to Qdrant: {e}")
        print(f"  SKIP no text in: {filepath} (any earlier chunks of it removed from '{collection}')")
        return 0

    chunks = chunk_text(text)
    points = []
    refused = 0

    for i, chunk in enumerate(chunks):
        try:
            embedding = get_embedding(chunk)
        except EmbedError as e:
            print(f"  ERROR embedding {filepath}, chunk {i + 1} of {len(chunks)}: {e}")
            refused += e.refused
            continue

        doc_hash = hashlib.md5(chunk.encode()).hexdigest()
        points.append(PointStruct(
            id=point_id(source, i),
            vector=embedding,
            payload={
                "text": chunk,
                "source": source,
                "filename": filepath.name,
                "chunk_index": i,
                "total_chunks": len(chunks),
                "hash": doc_hash
            }
        ))

    if points:
        try:
            client.upsert(collection_name=collection, points=points)
            # The file may have shrunk: drop its chunks past the new end.
            delete_chunks(client, collection, source, len(chunks))
        except Exception as e:
            raise IngestError(f"writing to Qdrant: {e}")

    missing = len(chunks) - len(points)
    if missing:
        advice = "run again"
        if refused == missing:
            advice = "the embedding server refused the others, so running again will not help"
        raise IngestError(
            f"{filepath}: only {len(points)} of {len(chunks)} chunks embedded; {advice}"
        )

    print(f"  ✓ {filepath.name}: {len(chunks)} chunks")
    return len(chunks)

def ingest_directory(directory: str, collection: str, extensions: List[str]) -> Tuple[int, int]:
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
    
    # rglob passes over a folder it may not list without a word.
    unlisted = []
    for _ in os.walk(dir_path, onerror=unlisted.append):
        pass
    for e in unlisted:
        print(f"  ERROR reading {e.filename}: {e.strerror}")
    failed = len(unlisted)

    # Compared in lower case: rglob("*.pdf") passes over REPORT.PDF on Linux.
    wanted = tuple(ext.lower() for ext in extensions)
    for filepath in sorted(dir_path.rglob("*")):
        if not filepath.name.lower().endswith(wanted):
            continue
        # A package folder called chart.js, say. Not Path.is_dir(): it raises
        # where the folder may be listed but not entered; the read reports that.
        if os.path.isdir(filepath):
            continue
        try:
            total += ingest_file(filepath, collection)
        except IngestError as e:
            print(f"  ERROR {e}")
            failed += 1
    
    if total > 0:
        print(f"\n✓ Total: {total} chunks ingested into '{collection}'")
    else:
        print("\n⊘ No documents ingested")
    
    return total, failed

def ingest_directories() -> int:
    """Ingest DIRECTORIES; returns the exit status."""
    if not any(Path(directory).exists() for directory, _, _ in DIRECTORIES):
        print("ERROR: none of these directories exists (scripts/deploy-phase09.sh creates them):")
        for directory, _, _ in DIRECTORIES:
            print(f"  {directory}")
        return 1

    total = failed = 0
    for directory, collection, extensions in DIRECTORIES:
        chunks, errors = ingest_directory(directory, collection, extensions)
        total += chunks
        failed += errors

    print("\n=== Summary ===")
    print(f"Total documents ingested: {total} chunks")
    if failed:
        print(f"ERROR: {failed} file(s) or folder(s) not ingested, see above")
        return 1
    print("\nNext steps:")
    print("  Open WebUI needs no Qdrant setting: docker/compose.webui.yml points it at")
    print("  http://qdrant:6333. It does not read the collections filled here. To chat with")
    print("  documents, add them to a knowledge base (Workspace → Knowledge) and use # in a chat.")
    return 0

def ingest_files(files: List[str], collection: str) -> int:
    """Ingest the named files; returns the exit status."""
    total = 0
    failed = 0
    print(f"Collection: {collection}\n")
    for name in files:
        filepath = Path(name)
        try:
            if not filepath.is_file():
                raise IngestError(f"not a file: {name}")
            count = ingest_file(filepath, collection)
        except IngestError as e:
            print(f"  ERROR {e}")
            count = 0
        total += count
        failed += count == 0

    print(f"\nTotal: {total} chunks ingested into '{collection}'")
    if failed:
        print(f"ERROR: {failed} of {len(files)} file(s) not ingested")
    return 1 if failed else 0

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Chunk and embed documents into Qdrant.")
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
    
    if args.files:
        sys.exit(ingest_files(args.files, args.collection or "documents"))
    sys.exit(ingest_directories())

if __name__ == "__main__":
    main()
