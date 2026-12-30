- Running a storage setup script again, which `deploy-phase07.sh` does every time, no
  longer changes the owner of everything under `/data/models`, `/data/datasets` and the
  other trees. Piper's voice folder keeps its owner, and a large model tree is no longer
  walked. Only a directory that still belongs to root gets your user; where root owns
  files inside, the script prints the command to take them over.
- `setup-storage.sh` and `setup-storage-phase04.sh` no longer create directories that
  only their owner can open when your umask is strict. These two do not reopen
  directories that an earlier run left that way; `setup-storage.sh` prints the command for
  `/data` and `/data/loadout-manager`.
