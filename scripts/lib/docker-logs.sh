#!/usr/bin/env bash
# Log rotation of Docker's containers: the settings in /etc/docker/daemon.json and
# the containers that run without them. Docker's default driver (json-file) keeps
# every line a container prints until the container is removed, so without a
# `max-size` one noisy container can fill the disk.
# Used by deploy-phase02.sh (writes the settings), validate-phase13.sh and
# security-hardening-audit.sh (check them). Tested by scripts/tests/test-docker-logs.sh.

# docker_daemon_merge <text of daemon.json>: print the file with the settings phase
# 02 needs added. Only missing keys are added: whatever is set stays, and so does
# everything else in the file (address pools, DNS, data-root, ...). Prints nothing
# and returns 3 when nothing is missing, and 1 when the text is not a JSON object.
docker_daemon_merge() {
    python3 - "$1" <<'PYEOF'
import copy, json, sys

text = sys.argv[1]
try:
    conf = json.loads(text) if text.strip() else {}
    if not isinstance(conf, dict):
        raise ValueError("not a JSON object")
    before = copy.deepcopy(conf)
    runtimes = conf.setdefault("runtimes", {})
    opts = conf.get("log-opts", {})
    if not isinstance(runtimes, dict) or not isinstance(opts, dict):
        raise ValueError("runtimes and log-opts must be objects")
except ValueError as e:
    sys.exit(f"daemon.json: {e}")

runtimes.setdefault("nvidia", {"path": "nvidia-container-runtime", "runtimeArgs": []})
conf.setdefault("default-runtime", "nvidia")
# Another driver (journald, local, ...) has limits and options of its own. An empty
# one means Docker's default.
conf["log-driver"] = conf.get("log-driver") or "json-file"
if conf["log-driver"] == "json-file" and "max-size" not in opts:
    conf["log-opts"] = {"max-file": "3", **opts, "max-size": "100m"}
if conf == before:
    sys.exit(3)
print(json.dumps(conf, indent=2))
PYEOF
}

# docker_log_limit_state [daemon.json]: does a new container get a log size limit?
# Prints "limited", "unlimited" (also when there is no file) or "unreadable".
docker_log_limit_state() {
    local file=${1:-/etc/docker/daemon.json}
    [ -e "$file" ] || { echo unlimited; return 0; }
    python3 - "$file" 2>/dev/null <<'PYEOF' || echo unreadable
import json, sys

with open(sys.argv[1], encoding="utf-8") as f:
    text = f.read()
conf = json.loads(text) if text.strip() else {}
size = (conf.get("log-opts") or {}).get("max-size") or "-1"
limited = (conf.get("log-driver") or "json-file") != "json-file" or str(size) != "-1"
print("limited" if limited else "unlimited")
PYEOF
}

# containers_without_log_limit: print the name of each container, running or
# stopped, whose log can grow without end. A container keeps the log settings it was
# created with, so changing daemon.json does not change these. Returns 1 when Docker
# does not answer.
containers_without_log_limit() {
    local ids list
    ids=$(docker ps -aq 2>/dev/null) || return 1
    [ -n "$ids" ] || return 0
    # shellcheck disable=SC2086  # one argument per id
    list=$(docker inspect --format \
        '{{.Name}} {{.HostConfig.LogConfig.Type}} {{index .HostConfig.LogConfig.Config "max-size"}}' \
        $ids 2>/dev/null) || [ -n "$list" ] || return 1   # one removed meanwhile is fine
    awk '$2 == "json-file" && ($3 == "" || $3 == "-1") { sub(/^\//, "", $1); print $1 }' <<< "$list"
}
