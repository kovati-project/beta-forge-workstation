- `ingest-documents.py` has a time limit per file, `--max-file-seconds` (default
  120, 0 for none): a file whose reading and chunking take longer is passed over
  with a `SKIP` line ("took longer than N s"), keeps its earlier version, and the
  run goes on with the next file. The file is read in a child process that is
  ended at the limit, and that also ends by itself if the run is killed. Values
  above 86400 are refused.
- When stdout is not a terminal, the summary after Ctrl-C or SIGTERM also goes to
  stderr, so it is not lost with `| tee` or `| cat`, whose reader gets the same
  Ctrl-C. When output switches to stderr because its reader went away, the whole
  line now reaches stderr, not only its line end.
- The phase 9 guide says to check that a run has ended after a dropped connection
  before starting it again.
