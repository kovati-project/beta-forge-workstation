- Grafana, Label Studio, JupyterLab and the MinIO console are no longer reachable on
  their own ports from other machines. Check first that `https://ai.local/grafana/` opens
  there after the Authentik sign-in. The change applies when each container is created
  again. If the firewall rules were applied before, those for 3001, 8081, 8888 and 9001
  can be deleted (`docs/runbooks/ufw-setup.md`).
