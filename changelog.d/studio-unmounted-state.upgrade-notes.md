- **ComfyUI, InvokeAI and JupyterLab state: copy it out BEFORE `git pull` or `update.sh`.** The
  existing containers hold the only copy, and whatever removes or recreates them loses it: a
  loadout switch or Stop (UI, API or schedule), a reboot (`start-all.sh` re-activates the saved
  loadout, which runs `down` first), `sudo systemctl stop` or `restart ai-workstation` (the unit
  runs `down` on the training and studio stacks), a manual `bash scripts/start-all.sh`,
  `UPDATE_REACTIVATE_LOADOUT=1 bash scripts/update.sh`, `bash scripts/update-system.sh driver`,
  starting a stopped one of these services (the UI, or `deploy-phase07.sh` for JupyterLab), a
  manual `docker compose up -d`. If you have pulled already and none of that has happened since,
  the steps still work.

  On the host, as yourself (`sudo` only where written):
  1. Pause schedules and switches: `docker stop loadout-manager`. Running models keep serving;
     the UI, the API and the stable LLM address (`https://ai.local/v1`) are down until step 5.
     Until step 5, do **not** reboot, run `start-all.sh` or `systemctl stop|restart
     ai-workstation`, and leave ComfyUI, InvokeAI and JupyterLab alone: later changes are not
     copied.
  2. Create the directories (the setup script is not on the host before the pull):

     ```bash
     sudo mkdir -p /data/comfyui/user /data/comfyui/input /data/invokeai
     sudo chown "$(id -u):$(id -g)" /data/comfyui /data/comfyui/user /data/comfyui/input /data/invokeai
     ```

  3. Copy. First check that these two commands print no path or variable. A container for which
     one does has already been recreated: do **not** copy from it, as that reads the mounted
     directory itself, and the InvokeAI `tar` line would overwrite the files it is reading.

     ```bash
     docker inspect -f '{{range .Mounts}}{{println .Destination}}{{end}}' comfyui invokeai |
       grep -xE '/opt/ComfyUI/user|/invokeai'
     docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' jupyterlab | grep '^JUPYTERLAB_'
     ```

     Skip a container that does not exist (`docker ps -a`); `docker diff <name>` lists
     everything a container has changed. A "no such file" error from `docker cp` means there
     was nothing of that kind to keep.

     ```bash
     # ComfyUI (running or stopped)
     docker cp comfyui:/opt/ComfyUI/user/. /data/comfyui/user/
     docker cp comfyui:/opt/ComfyUI/input/. /data/comfyui/input/

     # InvokeAI, if it is running: its root without the three mounted folders
     docker exec invokeai tar -C /invokeai --exclude=./models --exclude=./outputs \
       --exclude=./databases -cf - . | tar -C /data/invokeai -xf -
     # InvokeAI, if it is stopped (docker exec fails): the settings, and custom nodes if you use any
     docker cp invokeai:/invokeai/invokeai.yaml /data/invokeai/
     mkdir -p /data/invokeai/nodes && docker cp invokeai:/invokeai/nodes/. /data/invokeai/nodes/
     # invokeai.yaml may hold API tokens. Run these after copying, which resets the modes
     chmod 600 /data/invokeai/invokeai.yaml
     chmod 750 /data/invokeai

     # JupyterLab (running or stopped)
     mkdir -p /data/notebooks/.jupyterlab/user-settings /data/notebooks/.jupyterlab/workspaces
     docker cp jupyterlab:/home/jovyan/.jupyter/lab/user-settings/. /data/notebooks/.jupyterlab/user-settings/
     docker cp jupyterlab:/home/jovyan/.jupyter/lab/workspaces/. /data/notebooks/.jupyterlab/workspaces/
     ```

  4. `bash scripts/update.sh` (without `UPDATE_REACTIVATE_LOADOUT=1`), which also rebuilds the
     loadout manager; after a plain `git pull` instead, run `bash scripts/deploy-ui.sh`, so that
     the manager is the new one (its switch error names the setup script). Then
     `bash scripts/setup-storage-phase04.sh`. A host that skips it cannot activate
     `image-studio`: Docker refuses the missing ComfyUI directories.
  5. `docker start loadout-manager`, then switch loadouts as usual. Do not repeat step 3 after
     that.
