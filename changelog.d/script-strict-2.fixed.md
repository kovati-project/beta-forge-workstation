- `-h` / `--help` on `deploy-phase11.sh`, `validate-phase11.sh`,
  `validate-phase13.sh`, `security-hardening-audit.sh` and `healthcheck.sh` now
  prints a usage text and does nothing else (`bash scripts/deploy-phase11.sh --help`
  used to start the deploy). These scripts now refuse any other argument with exit 2
  before doing anything; they used to ignore it.
- The same five scripts now run with `set -u`: a variable that does not exist stops
  the script instead of being read as empty. What they do after a failed command or
  check is unchanged.
- The security audit and the phase 11 and 13 validation no longer report a result
  they could not get (no Docker, no `sudo`, an unreadable file): they say it was not
  checked. The audit now counts really privileged containers (cAdvisor is named as
  intended) and no longer asks for a `sudo` password (run `sudo -v` first), and
  `validate-phase11.sh` works from any directory.
- The security audit counts a container started as `root` or uid 0 as running as
  root, not only one started without a user. Its volume check now reads the
  mounts in the compose files (it used to count lines of text) and names each
  Docker socket or broad host mount.
- The audit now counts capability drops in both ways of writing them, and read-only root
  filesystems without the options of volumes.
