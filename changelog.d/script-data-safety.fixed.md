- `stage-hf-upload.sh` could delete or change a served model: with `STAGE_DIR` set
  to the models directory, its parent or another directory in use, or when the model
  has a `LICENSE` or `convert-fp8-block.py` of its own. It also deleted every staged
  folder when the repo id had no name after the `/`. It now refuses such settings and
  replaces those files instead of writing into them. Model directories with a space,
  and a models directory reached through a symlink, now work (#682).
- `sync-and-deploy.ps1 -Method Rsync -Delete` now refuses a directory that held other
  files before the script first copied to it, unless `-Force` is given; `-DryRun` shows
  what would go. A copy made by an older version needs `-Force` once. Files with `.env`
  in their name are not sent (`.env.example` is), a git worktree counts as a git
  checkout, and a home directory with a space works (#682).
- `install-backup-timer.sh` works in a checkout whose path has a space (#682).
