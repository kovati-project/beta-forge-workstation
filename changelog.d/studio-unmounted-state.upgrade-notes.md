- **Before the next loadout switch or Stop** after pulling, on the host, as yourself (not with
  `sudo`):
  1. `bash scripts/setup-storage-phase04.sh` creates `/data/comfyui/{user,input}` and
     `/data/invokeai`. Without it Docker creates them as root, and ComfyUI may be unable to save
     workflows or take uploads.
  2. Copy out what the existing containers hold; the next switch removes them. Skip a container
     that does not exist (`docker ps -a`); `docker diff <name>` lists everything a container has
     changed.

     ```bash
     docker cp comfyui:/opt/ComfyUI/user/. /data/comfyui/user/
     docker cp comfyui:/opt/ComfyUI/input/. /data/comfyui/input/
     # InvokeAI's root without the three mounted folders; the container must be running
     docker exec invokeai tar -C /invokeai --exclude=./models --exclude=./outputs \
       --exclude=./databases -cf - . | tar -C /data/invokeai -xf -
     mkdir -p /data/notebooks/.jupyterlab/user-settings /data/notebooks/.jupyterlab/workspaces
     docker cp jupyterlab:/home/jovyan/.jupyter/lab/user-settings/. /data/notebooks/.jupyterlab/user-settings/
     docker cp jupyterlab:/home/jovyan/.jupyter/lab/workspaces/. /data/notebooks/.jupyterlab/workspaces/
     ```

     A "no such file" error from `docker cp` means there was nothing of that kind to keep.
