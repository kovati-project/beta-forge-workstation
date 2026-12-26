- `validate-phase05.sh` no longer fails when ComfyUI is not running: it checks
  ComfyUI only while it runs (the `image-studio` loadout) and prints a `SKIP`
  line otherwise.
