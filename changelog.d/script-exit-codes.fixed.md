- `ingest-documents.py` without file names exited 0 even when files could not be read, embedded or
  stored. It now goes on with the other files and exits 1. It also exits 1 if none of the
  `/data/documents/` directories exists; an empty directory is still fine. Its next steps, and
  those of `deploy-phase09.sh`, no longer ask you to point Open WebUI at Qdrant (the address
  given did not work from inside its container): the compose file already does.
- `setup-minio-buckets.sh` added a second expiry rule on `outputs` when `OUTPUTS_EXPIRY_DAYS`
  changed, and the shorter one won. It now changes its own rule and removes extra copies of it.
  A rule you added by hand with `mc` for the whole bucket with only a number of days looks the
  same, so with the variable set it is changed or removed too. Rules with a prefix, tags, size
  limits, an expiry date, other actions or a name of their own are left alone. Without the
  variable an existing rule, in days or by date, is kept and nothing is added beside it.
  `--check` reports a different period with the number of days found. A value that is not a whole number of days is
  refused. The script now needs `python3` on the host.
- `deploy-all.sh` exited 0 when it skipped a phase because its script was missing; it now exits 1
  and names the phase.
