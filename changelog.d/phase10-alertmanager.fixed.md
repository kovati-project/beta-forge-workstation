- `deploy-phase10.sh` checks Alertmanager: one that does not answer on :9093 (a crash
  loop on a configuration it cannot load, for example) is listed under the failed
  services with its log, and the script exits 1 instead of reporting "Setup Complete".
