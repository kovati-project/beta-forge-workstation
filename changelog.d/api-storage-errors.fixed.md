- `GET /api/storage/list` and `GET /api/storage/detail?type=filesystem` no longer answer 500
  when an entry is removed while the directory is being listed; the entry is left out. `detail`
  for a path that is a file now answers 404 (it was 500).
- `GET /api/storage/preview`: `total_lines` is now the number of lines in the file (it was 1 for
  an empty file, and one more than `n` for any longer file). It is `null` for a file larger than
  the 256 KiB that preview reads.
- The storage summary and the Postgres database detail now close their Postgres connection when
  a query fails.
