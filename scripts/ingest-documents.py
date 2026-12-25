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

Exit: 0 ok, 1 a service or package is missing or a named FILE was not ingested,
      2 usage
"""
import argparse
import sys
import hashlib
import uuid
from pathlib import Path
from typing import List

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
        print(f"  ERROR getting embedding: {e}")
        return None

def chunk_text(text: str) -> List[str]:
    """Split text into overlapping chunks."""
    words = text.split()
    chunks = []
    for i in range(0, len(words), CHUNK_SIZE - CHUNK_OVERLAP):
        chunk = " ".join(words[i:i + CHUNK_SIZE])
        if chunk.strip():
            chunks.append(chunk)
    return chunks

class IngestError(Exception):
    """A file that could not be ingested (completely)."""

def read_text(filepath: Path) -> str:
    """Text of a file; PDFs are extracted with pypdf (optional dependency)."""
    if filepath.suffix.lower() != ".pdf":
        return filepath.read_text(encoding="utf-8", errors="ignore")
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
    # Absolute, so the IDs do not depend on the directory the script is run from.
    source = str(filepath.resolve())

    try:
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

    for i, chunk in enumerate(chunks):
        embedding = get_embedding(chunk)
        if embedding is None:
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

    if len(points) < len(chunks):
        raise IngestError(
            f"{filepath}: only {len(points)} of {len(chunks)} chunks embedded; run again"
        )

    print(f"  ✓ {filepath.name}: {len(chunks)} chunks")
    return len(chunks)

def ingest_directory(directory: str, collection: str, extensions: List[str]) -> int:
    """Ingest all matching files from directory."""
    dir_path = Path(directory)
    
    if not dir_path.exists():
        print(f"ERROR: Directory not found: {directory}")
        return 0
    
    total = 0
    print(f"\nIngesting from: {directory}")
    print(f"Collection: {collection}")
    print(f"Extensions: {extensions}\n")
    
    for ext in extensions:
        for filepath in sorted(dir_path.rglob(f"*{ext}")):
            try:
                total += ingest_file(filepath, collection)
            except IngestError as e:
                print(f"  ERROR {e}")
    
    if total > 0:
        print(f"\n✓ Total: {total} chunks ingested into '{collection}'")
    else:
        print(f"\n⊘ No documents ingested")
    
    return total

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
    
    # Example ingestion patterns (customize as needed)
    ingest_patterns = [
        ("/data/documents/research", "research", [".pdf", ".md", ".txt", ".html"]),
        ("/data/documents/code", "code", [".py", ".js", ".ts", ".go", ".md"]),
        ("/data/documents/security", "security", [".md", ".txt"]),
    ]
    
    total_ingested = 0
    for directory, collection, extensions in ingest_patterns:
        count = ingest_directory(directory, collection, extensions)
        total_ingested += count
    
    print(f"\n=== Summary ===")
    print(f"Total documents ingested: {total_ingested} chunks")
    print("\nNext steps:")
    print("  1. Open WebUI: Admin → Documents → Qdrant configuration")
    print("  2. Create knowledge base and upload PDFs")
    print("  3. Query: Use # to reference knowledge base in chat")

if __name__ == "__main__":
    main()
