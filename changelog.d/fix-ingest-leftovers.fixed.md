- `scripts/ingest-documents.py` writes its output line by line, so a run through a pipe or
  `ssh host "..."` shows progress as it goes, and nothing printed is lost when it is stopped.
  If the reader of the output goes away (`| head`, a dropped ssh connection, a `| tee` stopped
  by Ctrl-C), the output goes to stderr or is dropped and the run still ingests every file; so it
  does after SIGHUP. Ctrl-C or SIGTERM now ends the run with a short summary (files done, the file
  it was on, what to do next) instead of a traceback; exit 130 or 143. Through ssh, Ctrl-C reaches
  the script only with `ssh -t`.
- Limits per file, each with a `SKIP` line that names the limit: `--max-file-mb` (default 100),
  `--max-pages` for PDFs (default 2000) and `--max-chunks` (default 5000); 0 turns a limit off.
  A file over a limit is not embedded and keeps its earlier version; in a directory run it does
  not change the exit status, and the summary counts it. The text is now chunked as it is
  embedded, so memory stays a few times the file's size instead of tens of times. The chunks
  themselves are the same as before.
- An encrypted (AES) PDF that needs no password failed with pypdf's "cryptography>=3.1 is
  required"; the install instructions now include `cryptography`, and without it the script says
  to install it. A PDF that needs a password is reported as such.
