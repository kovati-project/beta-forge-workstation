- `scripts/backup.sh` now lists the folders with user data that it does not archive
  (`/data/documents`, `outputs`, `audio`, `unsloth`, `openhands/workspace`, `openhands/overseer`)
  as `SKIPPED` when they hold files. Before, the manifest did not mention them.
