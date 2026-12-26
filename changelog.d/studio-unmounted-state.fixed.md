- A loadout switch or Stop no longer loses ComfyUI's saved workflows, settings and uploaded
  images (now in `/data/comfyui/user` and `/data/comfyui/input`), InvokeAI's `invokeai.yaml` and
  the rest of its root (`/data/invokeai`), or JupyterLab's settings and workspace layouts (now in
  `/data/notebooks/.jupyterlab`). The README lists what each app keeps and loses.
- `image-studio` does not start while `/data/comfyui/user` or `/data/comfyui/input` is missing
  (Docker would create them as root and ComfyUI could not save); the switch error names
  `scripts/setup-storage-phase04.sh`, and `start-all.sh` reports either one owned by root.
