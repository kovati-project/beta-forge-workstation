- Deleting a backup is now refused, with the reason, while the run may still be in use, the
  nightly timer's run too: while `backup.sh` is working on it (its MinIO copy included), and,
  for a run with no complete `MANIFEST.txt`, until nothing in it has been written for 6 hours.
  Until now only a backup started from the UI was protected. A link in place of a run
  directory is not deleted either.
- A large or slow backup disk no longer holds up other API requests while the backup runs are
  read.
