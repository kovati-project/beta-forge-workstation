- Running a storage setup script again, which `deploy-phase07.sh` does every time, no
  longer changes the owner of everything under `/data/models`, `/data/datasets` and the
  other trees. Piper's voice folder keeps its owner. Only a directory that still belongs
  to root gets your user. The scripts still look through the trees, reading only, for
  files that root owns at any depth; where there are some, they name the folders and
  print the command to take them over. `deploy-phase07.sh` shows that note again at its
  end.
- `setup-storage.sh` and `setup-storage-phase04.sh` no longer create directories that
  only their owner can open when your umask is strict. These two do not reopen
  directories that an earlier run left that way; `setup-storage.sh` prints the command for
  `/data` and `/data/loadout-manager`.
