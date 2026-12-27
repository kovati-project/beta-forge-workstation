- `sync-checkpoints.sh`: a source that cannot be uploaded (for example because a
  training is writing there) no longer stops the others. The run names it at the
  end, exits 1 and deletes nothing. A file rewritten during the upload now fails
  its source too, even when its size stays the same: that copy used to count as
  good. A source folder that cannot be read, or lies behind a link to a missing one
  (a disk that is not mounted), fails too, instead of being skipped as if it were empty.
- `sync-checkpoints.sh` refuses any word it does not know (exit 2) before
  uploading or deleting anything. It used to take `dry-run`, without the dashes,
  as a profile name and run for real. The profile name, which was ignored, is no
  longer accepted: remove it from any hook that passes one.
- `sync-checkpoints.sh` retention no longer deletes anything of a source while
  one of its marked copies is dated later than the run (a clock was or is wrong),
  and Ctrl-C now stops the run instead of going on to the next deletion.
