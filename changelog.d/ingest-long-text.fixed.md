- `scripts/ingest-documents.py` cut chunks by word count only, so minified code, text without spaces
  or an embedded base64 image could make a chunk longer than the embedding model takes, and the
  file was never ingested completely. A chunk over 8000 characters is now cut into overlapping
  pieces; shorter ones are as before. Of HTML files only the visible text is stored now, not tags,
  scripts and styles, and the data of base64 `data:` URIs is cut out of Markdown: run it again on
  such files to replace their chunks. When the embedding server refuses a chunk, its message and the
  file are shown, and the script no longer says to run it again.
