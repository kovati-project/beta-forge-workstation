- Grafana, Label Studio, JupyterLab and the MinIO console are no longer reachable on
  their own ports from other machines. Check first that `https://ai.local/grafana/` opens
  there after the Authentik sign-in. A client that uses Grafana's API on port 3001 from
  another machine stops working. The change applies when each container is created again,
  and `update.sh` leaves a running JupyterLab as it is: until it is created again, which
  ends its kernels, port 8888 stays open. `docker ps --format '{{.Names}} {{.Ports}}'`
  shows the ports in use; `setup-ufw.sh --check` reads only the compose files. If the
  firewall rules were applied before, those for 3001, 8081, 8888 and 9001 can be deleted
  (`docs/runbooks/ufw-setup.md`).
