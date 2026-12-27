- Custom loadouts: saving one in the Loadout editor no longer removes the
  `incompatible_with` entries you added to `custom-profiles.yaml` by hand. A save
  through the API or the assistant that leaves the field out keeps them too, and
  `[]` removes them. The editor has no field for them: to take one out, edit
  `/data/loadout-manager/custom-profiles.yaml`. Entries that an earlier save
  removed do not come back; add them again. Comments in that file are still lost
  on every save.
- Text training (Axolotl): a new `train.jsonl` could train on the old data
  without an error, because data prepared by an earlier run was reused when the
  settings and the dataset folder matched. Every start now prepares the data from
  your files, also with your own copies of `qlora_4gpu.yml`, from the next time
  `training-lora-text` is activated. If you changed your data after a run and
  trained again with the same settings, check that model: it may hold the old
  data. The old prepared data in `/data/datasets/text/.cache` is no longer read;
  delete it to free the space (`sudo rm -rf /data/datasets/text/.cache`).
- `docker/.env.example`: after changing `LLM_PROXY_API_KEY`, loadout-manager
  needs no recreate, but `openhands` and `openhands-overseer` do (and OpenHands
  needs the new key in its Settings). Without Langfuse keys, `/api/traces`
  answers 503, not `available: false`.
- Text training (Axolotl): `qlora_4gpu.yml`, `smoke_test.yml` and the lines the
  Training wizard shows named `train.jsonl` without its folder, so axolotl looked
  for it in its own working directory and stopped with `Unable to find`. They
  now name the file itself. This was tried with the data library axolotl uses,
  not in a training run. Your own copies of `qlora_4gpu.yml` need the same
  change. Replace these lines
  ```yaml
    - path: /workspace/datasets/formatted
      type: alpaca
      data_files:
        - train.jsonl
  ```
  with these (with your file's name, if it is another one)
  ```yaml
    - path: /workspace/datasets/formatted/train.jsonl
      type: alpaca
  ```
