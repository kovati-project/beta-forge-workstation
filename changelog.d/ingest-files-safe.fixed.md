- `scripts/ingest-documents.py`: a problem with one file or name is reported with that name, counts
  as failed, and the run goes on with the others, also for names and PDF text that are not valid
  Unicode. Names are printed with control characters written as escapes.
- Without file names it reads only regular files that resolve inside the given directory, and
  prints a `SKIP` line for what it passes over: pipes, devices, links that lead outside the
  directory, and linked subfolders (not followed); the summary counts them. Name a file on the
  command line to ingest it from elsewhere. Chunks that an earlier run stored through a link stay
  in the collection.
- Text must be UTF-8 (with or without BOM) or UTF-16 with a BOM; an HTML page may name another
  charset. Other files, binary ones included, are refused and keep their earlier chunks. Before,
  bytes that were not UTF-8 were left out without a word, so a file with a single such byte now
  fails until it is converted; if it was ingested before, convert it and run again.
- An HTML page labelled `iso-8859-1` or `us-ascii` is read as `windows-1252`, as browsers do. A
  page of plain ASCII is read even if its charset name is unknown.
- A file that starts with `%PDF-` is read as a PDF whatever its name.
