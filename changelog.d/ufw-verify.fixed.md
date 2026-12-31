- `scripts/setup-ufw.sh` now verifies the loaded rules before reporting success,
  and `--check` compares both the rule files and the loaded rules with what you
  ask for. Before changing anything, `--apply` accounts for existing deny, reject
  and limit rules that come before the SSH allow, checks for overlap between your
  networks and the Docker subnets, and checks free space and the ufw rule files.
  It reports leftover rules and rules open to any source; the new
  `--remove-leftovers` deletes the ones the script itself added. SSH ports are also
  read from `ListenAddress` and an active `ssh.socket`. The runbook has new steps
  for before and after applying.
