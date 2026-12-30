- `scripts/ingest-documents.py` writes a file's chunks in batches, so a large file (more than
  roughly 1,700 chunks) is now stored; before, Qdrant refused the single write.
- Old text no longer stays next to new: once the first batch of a changed file is written, the rest
  of its earlier version is removed, also under the numbers of chunks that could not be embedded.
  The other chunks are stored and the script exits 1, as before. A file of which nothing could be
  embedded keeps its earlier version. If you have changed files that failed partly before, run
  them again.
- After 5 failed embeddings in a row (refusals of a text do not count) it embeds a short test
  text. If that fails too, it stops instead of trying every remaining chunk; if it works, it goes
  on with the rest of the file and the later files.
- It stops after 3 requests to Qdrant in a row that were not answered in time. Do not run two
  ingests of the same files at the same time.
- A write may take 60 seconds instead of 5; one that times out is reported as not known to be
  stored. A missing collection is reported before anything is embedded, and Qdrant errors name the
  file. One Qdrant connection is used for the whole run.
