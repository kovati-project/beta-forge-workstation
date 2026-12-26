- Backup: a training checkpoint that is written, removed or renamed while the
  recent-checkpoints archive is made no longer fails the whole backup. Both are
  listed under a new "## Warnings (not a failure)" section of MANIFEST.txt. A
  tar or find error is accepted only when its messages show such a race; any
  other error, an error whose messages were lost, or an archive that ends up
  with none of the listed files still fails the run. A directory archive that
  changed while being read is listed under Warnings too.
