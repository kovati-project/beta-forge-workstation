- `scripts/backup.sh` also lists models that a run does not archive as `SKIPPED`:
  `/data/models/comfyui` (except the LoRAs), `/data/models/invokeai` and, in mode `all`,
  `/data/models/vllm`. Models merged, converted or trained here cannot be downloaded again.
