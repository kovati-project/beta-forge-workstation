- Grafana, Label Studio, JupyterLab and the MinIO console are no longer reachable on
  their own ports from other machines. Check first that all four open there through Caddy
  after the Authentik sign-in: `https://ai.local/` with `grafana/`, `label-studio/`,
  `jupyter/` and `minio/`. Programs on other machines that use these ports (an editor
  connected to JupyterLab, scripts for the Label Studio or Grafana API) stop working and
  need an SSH tunnel. S3 clients on port 9000 are not affected.
- The change applies when each container is created again. `update.sh` leaves a running
  JupyterLab as it is, so port 8888 stays open until you run
  `docker compose -f docker/compose.training.yml up -d --no-deps --force-recreate jupyterlab`.
  This ends running kernels, and packages installed by hand and files outside the mounted
  folders are lost. `docker ps --format '{{.Names}} {{.Ports}}'` shows the ports in use;
  `setup-ufw.sh --check` reads only the compose files. If the firewall rules were applied
  before, those for 3001, 8081, 8888 and 9001 can be deleted (`docs/runbooks/ufw-setup.md`).
