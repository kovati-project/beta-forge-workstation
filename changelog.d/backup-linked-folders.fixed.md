- `scripts/backup.sh`: a source folder that is a symlink (`/data/models/comfyui/loras`, `/data/models/vllm`)
  is archived with its files; before, the archive held only the link. Recent checkpoints are also found
  when `/data/checkpoints` is a symlink; before, the run said that none had been modified.
