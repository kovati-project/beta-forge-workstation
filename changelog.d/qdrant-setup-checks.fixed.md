- `scripts/setup-qdrant.py` said `ok` for existing collections that `ingest-documents.py` cannot write
  to (named or sparse-only vectors) and for another distance or a `uint8` datatype. It now says what is
  different and exits 1, as it did for another vector size. It changes nothing, and says how to recreate
  the collection (`plan/deployment/phase09-storage-rag.md`), which deletes what is in it.
- Two runs of it at the same time both succeed; a collection the other run just created failed both.
- A URL that answers but is not Qdrant was reported as `OK`; it now ends with exit code 3.
