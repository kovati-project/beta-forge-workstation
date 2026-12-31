#!/usr/bin/env bash
# Test harness for #134 (FR-21, script defects):
#   reset-secrets.sh      real project-prefixed volume names; `down` covers
#                         profiled services (--profile '*') and every stack
#   init-secrets.sh       backs up docker/.env, keeps non-generated keys, refuses
#                         to render into a directory
#   systemd ExecStop      one `down --profile '*'` per stack, in the generated
#                         unit and in the template configs/systemd/ai-workstation.service.in
#   n8n key cleanup       never deletes /data/n8n/config
#   deploy-phase13.sh     works from any cwd
#   update-system.sh      activate advice; `down --profile '*'` with errors shown
#   update-system.sh      images: active loadout + non-GPU defaults, --all-profiles,
#                         repo-root paths, pull errors surfaced (#169); every
#                         docker/compose.*.yml is in the "all" list (#181)
#   update-system.sh      check: a failing `pull --dry-run` is shown and exits
#                         non-zero (#181); every stack is dry-run, profiles on,
#                         and one failing stack does not stop the rest (#188)
#   update-system.sh      driver: keeps the open / proprietary kernel module
#                         flavour, --open / --proprietary / --dry-run, refuses
#                         proprietary on a Blackwell GPU
#   deploy-phase02.sh,    the same flavour rules (scripts/lib/nvidia-driver.sh),
#   install-nvidia.sh     under set -e; a refusal changes nothing
#   remove_orphan         refuses a running container, removes a stopped one (#169)
#   runbook step 6        renders init.sql and searxng before the first `up`
#   setup-minio-buckets.sh  password kept out of argv (#407); outputs expiry: its own
#                         rule is changed, not doubled, the operator's rules are
#                         left alone, --check changes nothing
#
# (start-all.sh, update.sh, deploy-phase03.sh and deploy-phase07.sh are covered
# in test-gpu-safe-start.sh, which has the stubs for them.)
#
# Runs copies of the real scripts inside a temporary repo, against stub `docker`,
# `curl`, `sudo`, `systemctl` and `sleep` on PATH. Nothing touches a Docker
# daemon, systemd, the loadout-manager, /etc or /data. What it can NOT prove: how
# the real docker CLI treats `--profile '*'` or what real systemd does with the
# unit (it only checks the text).
#
# Usage: bash scripts/tests/test-script-defects.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

# ── a throwaway repo with copies of the real scripts, compose files, templates ─
REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/postgres" "$REPO/configs/searxng" \
    "$REPO/configs/authentik" "$REPO/configs/caddy" "$WORK/elsewhere" "$WORK/systemd"
cp "$REAL_ROOT"/scripts/{reset-secrets,init-secrets,update-system,deploy-phase13}.sh "$REPO/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$REAL_ROOT"/docker/compose.*.yml "$REPO/docker/"
cp "$REAL_ROOT"/configs/postgres/init.sql.template "$REPO/configs/postgres/"
cp "$REAL_ROOT"/configs/searxng/settings.yml.template "$REPO/configs/searxng/"
echo "example.test { respond OK }" > "$REPO/configs/caddy/Caddyfile.security"
# init-secrets.sh collects entropy from /dev/tty when it can open one. The copy
# used by most tests has the path pointed at nothing, so a developer running this
# in a terminal is never asked to type; one test below runs the real file with no
# controlling terminal instead.
sed 's#/dev/tty#/nonexistent/tty#g' "$REAL_ROOT/scripts/init-secrets.sh" > "$REPO/scripts/init-secrets-notty.sh"
# setup-systemd-service.sh writes to /etc and needs root: point it at a temp dir
# and drop the root check, in a copy.
sed -e "s#/etc/systemd/system#$WORK/systemd#g" -e 's#"\$EUID" -ne 0#0 -ne 0#' \
    "$REAL_ROOT/scripts/setup-systemd-service.sh" > "$REPO/scripts/setup-systemd-service.sh"
# the unit template it renders (#279)
mkdir -p "$REPO/configs/systemd"
cp "$REAL_ROOT"/configs/systemd/* "$REPO/configs/systemd/"
for s in start-all.sh healthcheck.sh backup.sh install-backup-timer.sh; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/$s"
done
# deploy-phase13 writes under /data and /var/log with sudo (stubbed); keep its
# own paths out of the real filesystem anyway.
sed "s#/data/#$WORK/data/#g; s#/var/log/#$WORK/log/#g" "$REAL_ROOT/scripts/deploy-phase13.sh" > "$REPO/scripts/deploy-phase13.sh"

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
mkdir -p "$STUB"

# docker stub. Knobs (env):
#   STUB_VOLUMES="a b"      volumes that exist (`docker volume ls`)
#   STUB_VOLUMES_FAIL=1     `docker volume ls` fails
#   STUB_FAIL_DOWN="f ..."  `docker compose -f <f> ... down` exits 1 for these
#                           compose file basenames
#   STUB_DOCKER_LOG=file    every call appended as "docker <args>"
#   STUB_PS="a b"           running containers (`docker ps --format '{{.Names}}'`)
#   STUB_FAIL_UP="f ..."    like STUB_FAIL_DOWN, for `up`
#   STUB_FAIL_RELOAD=1      `caddy reload` inside the container exits 1
#   STUB_DRIFT=1            containers were created from another compose config
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_DOCKER_LOG"
case "$1" in
  compose)
    file="" verb=""
    prev=""
    for a in "$@"; do
      [ "$prev" = "-f" ] && file=$(basename "$a")
      case "$a" in down|up|pull|config) verb=$a ;; esac
      prev=$a
    done
    if [ "$verb" = config ] && [[ " $* " == *" --hash "* ]]; then
      [ -z "${STUB_DRIFT:-}" ] || echo "${!#} new"
      exit 0
    fi
    if [ "$verb" = up ] && [[ " ${STUB_FAIL_UP:-} " == *" $file "* ]]; then
      echo "stub: compose up failed for $file" >&2; exit 1
    fi
    if [ "$verb" = config ]; then
      # `config --services`: services of the file; those behind `profiles:` only
      # when --profile '*' was given.
      star=0; prev=""
      for a in "$@"; do [ "$prev" = "--profile" ] && [ "$a" = "*" ] && star=1; prev=$a; done
      f=""; prev=""
      for a in "$@"; do [ "$prev" = "-f" ] && f=$a; prev=$a; done
      awk -v star=$star '
        function flush() { if (name != "" && (star || !prof)) print name; name="" }
        /^services:/ {ins=1; next}
        /^[a-z]/ {flush(); ins=0}
        ins && /^  [a-z0-9-]+:[ ]*$/ {flush(); name=$1; sub(/:$/,"",name); prof=0; next}
        ins && /^    profiles:/ {prof=1}
        END {flush()}' "$f"
      exit 0
    fi
    if [ "$verb" = pull ] && [[ " ${STUB_FAIL_PULL:-} " == *" $file "* ]]; then
      echo "stub: pull failed for $file" >&2; exit 1
    fi
    if [ "$verb" = down ] && [[ " ${STUB_FAIL_DOWN:-} " == *" $file "* ]]; then
      echo "stub: compose down failed for $file" >&2; exit 1
    fi ;;
  volume)
    if [ "$2" = ls ]; then
      [ -n "${STUB_VOLUMES_FAIL:-}" ] && { echo "stub: cannot reach the docker daemon" >&2; exit 1; }
      for v in ${STUB_VOLUMES:-}; do echo "$v"; done
    fi ;;
  inspect)
    # the health probe of lib/databases.sh: the databases and redis are healthy
    # running: only what STUB_PS lists, when it lists anything
    case "$*" in *State.Restarting*)
      running=true
      [[ -z "${STUB_PS:-}" || " $STUB_PS " == *" ${!#} "* ]] || running=false
      echo "healthy $running false t0"; exit 0 ;;
    esac
    case "$*" in *config-hash*) [ -z "${STUB_DRIFT:-}" ] || { echo old; exit 0; } ;; esac
    # STUB_ORPHANS="name:project:running ..." (running = true|false)
    name="" fmt=""
    for a in "${@:2}"; do case "$a" in --format|-*) ;; *Labels*|*State.Running*|*Config.Image*) ;; *) name=$a ;; esac; done
    for a in "$@"; do case "$a" in *Labels*) fmt=project ;; *State.Running*) fmt=running ;; *Config.Image*) fmt=image ;; esac; done
    for o in ${STUB_ORPHANS:-}; do
      IFS=: read -r n pr ru <<< "$o"
      if [ "$n" = "$name" ]; then
        # STUB_MOUNTS="volume ...": its volume mounts; STUB_MOUNTS_FAIL=1: unreadable
        case "$*" in *Mounts*)
          [ -z "${STUB_MOUNTS_FAIL:-}" ] || { echo "stub: inspect failed" >&2; exit 1; }
          for v in ${STUB_MOUNTS:-}; do echo "$v /in/$n"; done; echo; exit 0 ;;
        esac
        case "$fmt" in project) echo "$pr" ;; running) echo "$ru" ;; image) echo "stub/image:1" ;; esac
        exit 0
      fi
    done
    # STUB_IMAGES="name ...": images, which `inspect` without --type finds too
    [[ " $* " == *" --type container "* || " ${STUB_IMAGES:-} " != *" $name "* ]] || exit 0
    exit 1 ;;
  ps) for n in ${STUB_PS:-}; do echo "$n"; done ;;
  exec) [[ -z "${STUB_FAIL_RELOAD:-}" || "$*" != "exec caddy caddy reload"* ]] || exit 1 ;;
  images) for i in ${STUB_DANGLING:-}; do echo "$i"; done ;;
  rm) [ -z "${STUB_RM_FAIL:-}" ] || exit 1 ;;
  *) exit 0 ;;
esac
EOF
# curl: every probe succeeds. sudo: logged, never run. systemctl, sleep: no-ops.
cat > "$STUB/curl" <<'CURLEOF'
#!/usr/bin/env bash
# STUB_STATUS=<json> is served for GET /status; STUB_CURL_FAIL=1 makes curl fail.
# POST /stop (driver): logged as "curl POST /stop auth=yes|no"; STUB_STOP_CODE
# (default 200) is the HTTP code, STUB_STOP_UNREACH=1 = connection refused (exit 7).
# After a /stop, GET /status without STUB_STATUS serves STUB_STOP_STATUS
# (default: the stop finished with no error).
[ -n "${STUB_CURL_FAIL:-}" ] && exit 7
url="" out="" want_code="" method=GET auth=no
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out=$2; shift 2 ;;
    -w) want_code=1; shift 2 ;;
    -X) method=$2; shift 2 ;;
    -H) case "$2" in "Authorization: Bearer "*) auth=argv ;; esac; shift 2 ;;
    -K|--config)
      # the key must come this way, on stdin (-K -), never as -H on argv (#394)
      if [ "$2" = - ] && grep -q '^header = "Authorization: Bearer .' && [ "$auth" = no ]; then auth=yes; fi
      shift 2 ;;
    --max-time) shift 2 ;;
    http*) url=$1; shift ;;
    *) shift ;;
  esac
done
case "$url" in
  */stop|*/stop\?*)
    echo "curl $method /stop auth=$auth" >> "$STUB_DOCKER_LOG"
    echo "stop query: ${url##*/stop}" >> "$STUB_DOCKER_LOG"
    [ -n "${STUB_STOP_UNREACH:-}" ] && exit 7
    code=${STUB_STOP_CODE:-200}
    [ -n "$out" ] && echo '{"detail":"stub stop answer"}' > "$out"
    [ -n "$want_code" ] && printf '%s' "$code"
    exit 0 ;;
esac
if [ -n "${STUB_STATUS:-}" ]; then
  printf '%s' "$STUB_STATUS"
elif [[ "$url" == */status ]] && grep -q '^curl POST /stop' "$STUB_DOCKER_LOG" 2>/dev/null; then
  printf '%s' "${STUB_STOP_STATUS:-{\"active_profile\": null, \"switching\": false, \"last_error\": null\}}"
fi
exit 0
CURLEOF
# nvidia-smi: --query-gpu=driver_version (update-system.sh check) prints 590.00;
# --query-compute-apps (driver) lists STUB_GPU_APPS (one "pid, name" per ;);
# STUB_SMI_FAIL=1 = the driver is not answering. Keeps the host's off the tests.
cat > "$STUB/nvidia-smi" <<'SMIEOF'
#!/usr/bin/env bash
[ -n "${STUB_SMI_FAIL:-}" ] && { echo "NVIDIA-SMI has failed" >&2; exit 9; }
case "$*" in *driver_version*) echo 590.00; exit 0 ;; esac
[ -n "${STUB_GPU_APPS:-}" ] && echo "$STUB_GPU_APPS" | tr ';' '\n'
exit 0
SMIEOF
printf '#!/usr/bin/env bash\necho "sudo $*" >> "$STUB_DOCKER_LOG"\nexit 0\n' > "$STUB/sudo"
# `update-system.sh check` / `driver latest` ask apt: keep it off the host's.
# STUB_APT_LIST = what `apt list --upgradable` prints (default nothing);
# STUB_APT_FAIL=1: apt fails.
printf '#!/usr/bin/env bash\n[ -z "${STUB_APT_FAIL:-}" ] || { echo "E: stub apt error" >&2; exit 100; }\nprintf "%%s\\n" "${STUB_APT_LIST:-}"\n' > "$STUB/apt"
# systemctl: a no-op that records its arguments in $WORK/systemctl.log.
printf '#!/usr/bin/env bash\necho "$*" >> "%s/systemctl.log"\nexit 0\n' "$WORK" > "$STUB/systemctl"
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/sleep"
# dpkg-query (update-system.sh driver): STUB_DPKG = "<status> <package>" entries,
# separated by ";" (default: nothing installed). Like the real one, it lists only
# the packages that match a name pattern it was given.
cat > "$STUB/dpkg-query" <<'DPKGEOF'
#!/usr/bin/env bash
pats=()
for a in "$@"; do case "$a" in -*) ;; *) pats+=("$a") ;; esac; done
[ -z "${STUB_DPKG_WARN:-}" ] || printf '%b\n' "$STUB_DPKG_WARN" >&2
printf '%s\n' "${STUB_DPKG:-}" | tr ';' '\n' | while read -r st name; do
    for p in "${pats[@]}"; do
        # shellcheck disable=SC2053  # $p is a glob, as for dpkg-query
        if [[ "$name" == $p ]]; then printf '%s  %s\n' "$st" "$name"; break; fi
    done
done
DPKGEOF
chmod +x "$STUB"/*
# No loaded module and no GPUs unless a test says so: never the host's.
export NVIDIA_PROC_VERSION="$WORK/no-proc-version" NVIDIA_PCI_DIR="$WORK/no-pci"

export STUB_DOCKER_LOG="$WORK/docker.log"
RC=0
export RC WORK   # read by the `bash -c` predicates below
# run_in <cwd> <stdin-text> <script> [VAR=value | script-arg ...]: run a copied
# script from <cwd>. Words of the form NAME=value go into its environment; the
# rest are its arguments.
run_in() {
    local cwd=$1 input=$2 script=$3 a
    local -a envs=() args=()
    shift 3
    for a in "$@"; do
        if [[ "$a" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; then envs+=("$a"); else args+=("$a"); fi
    done
    # without the stub, reset-secrets.sh would take down the real stacks
    [ -x "$STUB/docker" ] || { echo "no docker stub in $STUB"; exit 1; }
    : > "$STUB_DOCKER_LOG"
    RC=0
    (cd "$cwd" && printf '%b' "$input" \
        | env PATH="$STUB:$PATH" ${envs[@]+"${envs[@]}"} bash "$REPO/scripts/$script" ${args[@]+"${args[@]}"}) \
        > "$WORK/out" 2> "$WORK/err" || RC=$?
}
out_has() { grep -Eq -- "$1" "$WORK/out" "$WORK/err"; }
err_has() { grep -Eq -- "$1" "$WORK/err"; }
log_has() { grep -Eq -- "$1" "$STUB_DOCKER_LOG"; }
rc_is()   { [ "$RC" = "$1" ]; }
rc_nonzero() { [ "$RC" != 0 ]; }

COMPOSE_FILES=$(cd "$REAL_ROOT/docker" && ls compose.*.yml)
# shellcheck source=../lib/databases.sh
source "$REAL_ROOT/scripts/lib/databases.sh"   # which stacks hold a database

# ══ reset-secrets.sh ══════════════════════════════════════════════════════════
echo "reset-secrets.sh"
seed_secret_files() {
    mkdir -p "$REPO/configs/authentik"
    printf 'GHCR_TOKEN=ghp_old\nAUTHENTIK_TOKEN=tok-keep-me\nHUGGINGFACE_TOKEN=hf_x\nVLLM_TAG=v0.99\n' > "$REPO/docker/.env"
    echo "POSTGRES_PASSWORD=x" > "$REPO/configs/authentik/.env"
    echo "x" > "$REPO/configs/postgres/init.sql"
    echo "x" > "$REPO/configs/searxng/settings.yml"
    rm -f "$REPO"/docker/.env.bak-*
}
seed_secret_files
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh \
    STUB_VOLUMES="ai-storage_postgres-data ai-storage_qdrant-data ai-monitoring_grafana-data ai-agentic_dify-db-data unrelated_postgres-data"
check "exits 0"                                              rc_is 0
for f in $COMPOSE_FILES; do
    check "down covers $f with --profile '*'"                log_has "compose -f docker/$f --profile \\* down"
done
check "volume advice uses the real project-prefixed names"   out_has 'docker volume rm ai-storage_postgres-data ai-storage_qdrant-data ai-agentic_dify-db-data ai-monitoring_grafana-data'
check "no bare volume names in the advice"                   bash -c '! grep -Eq "volume rm.* (postgres|qdrant|grafana|prometheus)-data" "$0"' "$WORK/out"
check "volumes that do not exist are not suggested"          bash -c '! grep -q "prometheus-data\|unrelated" "$0"' "$WORK/out"
check "docker/.env is removed"                               bash -c '[ ! -e "$0/docker/.env" ]' "$REPO"
check "docker/.env is backed up first (keeps AUTHENTIK_TOKEN)" bash -c 'grep -q "^AUTHENTIK_TOKEN=tok-keep-me" "$0"/docker/.env.bak-*' "$REPO"
check "the backup is mode 600"                               bash -c '[ "$(stat -c %a "$0"/docker/.env.bak-* 2>/dev/null || stat -f %Lp "$0"/docker/.env.bak-*)" = 600 ]' "$REPO"
check "rendered init.sql and settings.yml are removed"       bash -c '[ ! -e "$0/configs/postgres/init.sql" ] && [ ! -e "$0/configs/searxng/settings.yml" ]' "$REPO"

check "all removed: says the reset is complete"              out_has 'Reset complete.'

# rm fails on a folder for every user, root too
for file in configs/postgres/init.sql configs/searxng/settings.yml; do
    seed_secret_files
    rm "$REPO/$file"
    mkdir "$REPO/$file"
    run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh
    check "$file can't be removed: exits 1"                  rc_is 1
    check "  does not say it was removed"                    bash -c '! grep -q "$1 removed" "$0"' "$WORK/out" "$file"
    check "  nor that the reset is complete"                 bash -c '! grep -q "Reset complete" "$0"' "$WORK/out"
    check "  names it, with the reason from rm"              bash -c 'grep -qx "      $1" "$0" && grep -q "^rm: .*$1" "$0"' "$WORK/err" "$file"
    check "  the rest is done, the next steps are shown"     bash -c '[ ! -e "$1/docker/.env" ] && grep -q "bash scripts/deploy-all.sh" "$0"' "$WORK/out" "$REPO"
    check "  gives the command for a folder"                 bash -c 'grep -qF "sudo rmdir $1" "$0"' "$WORK/err" "$REPO/$file"
    rmdir "$REPO/$file"
done
# A folder this user can't look into: the file is there, but no test can see it.
if [[ $EUID -ne 0 ]]; then
    for file in configs/postgres/init.sql configs/searxng/settings.yml; do
        seed_secret_files
        chmod 000 "$REPO/${file%/*}"
        run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh
        chmod 755 "$REPO/${file%/*}"
        check "$file in a closed folder: exits 1"            rc_is 1
        check "  is not reported as removed or complete"     bash -c '! grep -Eq "$1 removed|Reset complete" "$0"' "$WORK/out" "$file"
        check "  is the only one named, with the command"    bash -c '[ "$(grep -c "^      configs/" "$0")" = 1 ] && grep -qx "      $1" "$0" && grep -qF "sudo rm -f $2/$1" "$0"' "$WORK/err" "$file" "$REPO"
    done
else
    echo "  skip closed folders (root can look into them)"
fi

# Copies left by an interrupted render hold the same secrets.
seed_secret_files
echo x > "$REPO/configs/searxng/settings.yml.tmp.123"
echo x > "$REPO/configs/postgres/.init.sql.abc"
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh
check "copies of an interrupted render are removed too"      bash -c '[ ! -e "$0/configs/searxng/settings.yml.tmp.123" ] && [ ! -e "$0/configs/postgres/.init.sql.abc" ]' "$REPO"

seed_secret_files
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh STUB_VOLUMES=""
check "no data volumes: says there is nothing to remove"     out_has 'nothing to remove'

seed_secret_files
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh STUB_VOLUMES_FAIL=1
check "docker volume ls fails: still lists prefixed names"   out_has 'docker volume rm ai-storage_postgres-data'

seed_secret_files
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh STUB_FAIL_DOWN="compose.webui.yml"
check "a failing down is reported with the compose error"    err_has 'stub: compose down failed for compose.webui.yml'
check "a failing down names the stack"                       err_has 'could not stop docker/compose.webui.yml'
check "the other stacks are still stopped"                   log_has 'compose.storage.yml --profile \* down'
check "the summary lists the stack that did not stop"        out_has 'did not stop cleanly: docker/compose.webui.yml'

# copies kept by a write that did not finish: init-secrets.sh must not offer the old
# secrets from them after the reset
seed_secret_files
cp "$REPO/docker/.env" "$REPO/docker/.env.bak-write-abc123"
printf 'GHCR_TOKEN=ghp_older\n' > "$REPO/docker/.env.bak-write-def456"
chmod 600 "$REPO"/docker/.env.bak-write-*
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh
check "pending copies: exits 0"                              rc_is 0
check "pending copies: none left under the restore name"     bash -c '! compgen -G "$0/docker/.env.bak-write-*"' "$REPO"
check "pending copies: kept under another name, mode 600"    bash -c 'set -- "$0"/docker/.env.bak-*-write-def456; grep -qx GHCR_TOKEN=ghp_older "$1" && [ "$(stat -c %a "$1")" = 600 ] && [ -e "${1%def456}abc123" ]' "$REPO"
check "pending copies: named before the question and after"  bash -c 'grep -q "docker/.env.bak-write-def456" "$0" && grep -Eq "bak-write-def456 renamed to docker/.env.bak-[0-9-]+-write-def456" "$0"' "$WORK/out"
check "pending copies: no value is printed"                  bash -c '! grep -q "ghp_\|tok-keep-me" "$0" "$1"' "$WORK/out" "$WORK/err"
check "pending copies: a later write is not refused"         bash -c 'printf "A=fake\n" > "$0/docker/.env"; source "$0/scripts/lib/env-file.sh"; env_file_complete "$0/docker/.env"' "$REPO"

seed_secret_files
rm "$REPO/docker/.env"
printf 'GHCR_TOKEN=ghp_older\n' > "$REPO/docker/.env.bak-write-def456"
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh
check "no docker/.env, a pending copy: renamed all the same" bash -c '! compgen -G "$0/docker/.env.bak-write-*" && compgen -G "$0/docker/.env.bak-*-write-def456"' "$REPO"

seed_secret_files
cp "$REPO/docker/.env" "$REPO/docker/.env.bak-write-abc123"
run_in "$WORK/elsewhere" 'n\n' reset-secrets.sh
check "answering n keeps a pending copy as it is"            test -f "$REPO/docker/.env.bak-write-abc123"
rm "$REPO/docker/.env.bak-write-abc123"

# loadout-manager keeps its copy one directory down
seed_secret_files
mkdir -p "$REPO/docker/env-pending"
printf 'GHCR_TOKEN=ghp_older\n' > "$REPO/docker/env-pending/.env.bak-write-api789"
run_in "$WORK/elsewhere" 'y\n' reset-secrets.sh
check "a loadout-manager copy: renamed too, into docker/"    bash -c '! compgen -G "$0/docker/env-pending/.env.bak-write-*" && compgen -G "$0/docker/.env.bak-*-write-api789"' "$REPO"

seed_secret_files
run_in "$WORK/elsewhere" 'n\n' reset-secrets.sh
check "answering n stops nothing"                            bash -c '! grep -q "compose" "$0"' "$STUB_DOCKER_LOG"
check "answering n keeps docker/.env"                        bash -c '[ -f "$0/docker/.env" ]' "$REPO"

# A y is waiting on stdin: an argument that got past the check would reset.
seed_secret_files
cp "$REPO/docker/.env" "$REPO/docker/.env.bak-write-abc123"
tree() { (cd "$REPO" && find docker configs -printf '%p %y %m %s %T@\n' | sort); }
for arg in --help -h --yes -y y ""; do
    before=$(tree)
    run_in "$WORK/elsewhere" 'y\ny\n' reset-secrets.sh "$arg"
    want=2
    [[ "$arg" != --help && "$arg" != -h ]] || want=0
    check "'$arg': exits $want"                              rc_is "$want"
    check "'$arg': docker is not called"                     test ! -s "$STUB_DOCKER_LOG"
    check "'$arg': no file is changed, added or removed"     test "$before" = "$(tree)"
    check "'$arg': nothing is asked"                         bash -c '! grep -q "This will stop" "$0" "$1"' "$WORK/out" "$WORK/err"
done
rm "$REPO/docker/.env.bak-write-abc123"

# ══ init-secrets.sh ═══════════════════════════════════════════════════════════
echo "init-secrets.sh"
OLD_ENV='# old
GHCR_USER=octo
GHCR_TOKEN=ghp_oldtoken
WEBUI_SECRET_KEY=old-webui-secret
LANGFUSE_DB_PASSWORD=oldlangfusepassword0123456789
AUTHENTIK_TOKEN=tok-keep-me
HUGGINGFACE_TOKEN=hf_keep_me
VLLM_TAG=v0.99.1
LOADOUT_API_KEY=first
LOADOUT_API_KEY=second
WORKSTATION_HOST=kovati.test
ALERTMANAGER_WEBHOOK_TOKEN=old-alertmanager-token
'
fresh_init_repo() {
    rm -rf "$REPO/docker/.env" "$REPO"/docker/.env.bak-* "$REPO/configs/authentik/.env" \
        "$REPO/configs/postgres/init.sql" "$REPO/configs/searxng/settings.yml" "$REPO/.gitignore"
    rmdir "$REPO/configs/postgres/init.sql" 2>/dev/null || true
}
fresh_init_repo
printf '%s' "$OLD_ENV" > "$REPO/docker/.env"
cp "$REPO/docker/.env" "$WORK/old.env"
# stdin: confirm overwrite, blank GitHub user, blank PAT
run_in "$WORK/elsewhere" 'y\n\n\n' init-secrets-notty.sh
check "regenerate over an existing .env: exits 0"            rc_is 0
check "the old .env is backed up unchanged"                  bash -c 'cmp -s "$0" "$1"/docker/.env.bak-*' "$WORK/old.env" "$REPO"
check "the backup is mode 600"                               bash -c '[ "$(stat -c %a "$0"/docker/.env.bak-* 2>/dev/null || stat -f %Lp "$0"/docker/.env.bak-*)" = 600 ]' "$REPO"
check "AUTHENTIK_TOKEN is preserved"                         grep -qx 'AUTHENTIK_TOKEN=tok-keep-me' "$REPO/docker/.env"
check "HUGGINGFACE_TOKEN is preserved"                       grep -qx 'HUGGINGFACE_TOKEN=hf_keep_me' "$REPO/docker/.env"
check "VLLM_TAG is preserved"                                grep -qx 'VLLM_TAG=v0.99.1' "$REPO/docker/.env"
check "a repeated key keeps its last value, once"            bash -c '[ "$(grep -c "^LOADOUT_API_KEY=" "$0")" = 1 ] && grep -qx "LOADOUT_API_KEY=second" "$0"' "$REPO/docker/.env"
check "generated secrets really are new"                     bash -c '! grep -qx "WEBUI_SECRET_KEY=old-webui-secret" "$0" && ! grep -q "oldlangfusepassword" "$0"' "$REPO/docker/.env"
check "blank GHCR answers keep the old GHCR credentials"     bash -c 'grep -qx "GHCR_USER=octo" "$0" && grep -qx "GHCR_TOKEN=ghp_oldtoken" "$0"' "$REPO/docker/.env"
check "WORKSTATION_HOST survives"                            grep -qx 'WORKSTATION_HOST=kovati.test' "$REPO/docker/.env"
check "ALERTMANAGER_WEBHOOK_TOKEN is new and written once (#330)" bash -c '[ "$(grep -c "^ALERTMANAGER_WEBHOOK_TOKEN=" "$0")" = 1 ] && grep -Eq "^ALERTMANAGER_WEBHOOK_TOKEN=[0-9a-f]{32}$" "$0"' "$REPO/docker/.env"
check "no key is written twice (GENERATED_KEYS is in step)"  bash -c '[ -z "$(grep -E "^[A-Za-z_][A-Za-z0-9_]*=" "$0" | cut -d= -f1 | sort | uniq -d)" ]' "$REPO/docker/.env"
check "the new .env is mode 600"                             bash -c '[ "$(stat -c %a "$0" 2>/dev/null || stat -f %Lp "$0")" = 600 ]' "$REPO/docker/.env"
check "init.sql was rendered with the new passwords"         bash -c '! grep -q "@[A-Z0-9_]*_PASSWORD@" "$0"' "$REPO/configs/postgres/init.sql"
check "the backup names are gitignored"                      bash -c 'd=$(mktemp -d) && git init -q "$d" && cp "$0/.gitignore" "$d" && cd "$d" && git check-ignore -q docker/.env.bak-20260101 && git check-ignore -q docker/.env.bak.20260101; rc=$?; rm -rf "$d"; exit $rc' "$REAL_ROOT"
check "tells the user where the backup is"                   out_has 'saved to docker/.env.bak-'

fresh_init_repo
printf '%s' "$OLD_ENV" > "$REPO/docker/.env"
cp "$REPO/docker/.env" "$WORK/old.env"
run_in "$WORK/elsewhere" 'y\nnewuser\nnewtoken\n' init-secrets-notty.sh
check "a new GHCR login replaces the old one"                bash -c 'grep -qx "GHCR_USER=newuser" "$0" && grep -qx "GHCR_TOKEN=newtoken" "$0"' "$REPO/docker/.env"

# One of the two alone is no login: asked again, and the saved token is not dropped.
for row in 'only a username|y\nnewuser\n\n' 'only a token|y\n\nghp_alone\n'; do
    label=${row%%|*}
    fresh_init_repo
    printf '%s' "$OLD_ENV" > "$REPO/docker/.env"
    run_in "$WORK/elsewhere" "${row#*|}\n\n" init-secrets-notty.sh
    check "$label, then blank: exits 0"                      rc_is 0
    check "$label: says that both are needed"                out_has 'enter both, or leave both blank'
    check "$label, then blank: the old pair is kept"         bash -c 'grep -qx "GHCR_USER=octo" "$0" && grep -qx "GHCR_TOKEN=ghp_oldtoken" "$0"' "$REPO/docker/.env"
    fresh_init_repo
    printf '%s' "$OLD_ENV" > "$REPO/docker/.env"
    run_in "$WORK/elsewhere" "${row#*|}newuser\nnewtoken\n" init-secrets-notty.sh
    check "$label, then both: the new pair is written"       bash -c 'grep -qx "GHCR_USER=newuser" "$0" && grep -qx "GHCR_TOKEN=newtoken" "$0"' "$REPO/docker/.env"
    check "$label: the token is not printed"                 bash -c '! grep -Eq "ghp_alone|newtoken" "$0/out" "$0/err"' "$WORK"
    fresh_init_repo
    printf '%s' "$OLD_ENV" > "$REPO/docker/.env"
    cp "$REPO/docker/.env" "$WORK/old.env"
    run_in "$WORK/elsewhere" "${row#*|}" init-secrets-notty.sh
    check "$label, then end of input: fails and says why"    bash -c '[ "$0" = 1 ] && grep -q "docker/.env not written" "$1"' "$RC" "$WORK/err"
    check "$label, then end of input: .env is untouched"     cmp -s "$WORK/old.env" "$REPO/docker/.env"
done

fresh_init_repo
printf '%s' "$OLD_ENV" > "$REPO/docker/.env"
cp "$REPO/docker/.env" "$WORK/old.env"
run_in "$WORK/elsewhere" 'n\n' init-secrets-notty.sh
check "answering n: .env is untouched"                       cmp -s "$WORK/old.env" "$REPO/docker/.env"
check "answering n: no backup is made"                       bash -c '! ls "$0"/docker/.env.bak-* >/dev/null 2>&1' "$REPO"

fresh_init_repo
run_in "$WORK/elsewhere" '\n\n' init-secrets-notty.sh
check "first run (no .env): exits 0"                         rc_is 0
check "first run: no backup, nothing 'kept'"                 bash -c '! ls "$0"/docker/.env.bak-* >/dev/null 2>&1 && ! grep -q "Kept from" "$0/docker/.env"' "$REPO"

# The carry-over finds the lines lib/env-file.sh's reader does (follow-up to #499):
# `export KEY=`, indentation and spaces around `=`. Each is kept as written.
fresh_init_repo
printf '%s\n' \
    'export HUGGINGFACE_TOKEN=hf_keep_me' \
    '  AUTHENTIK_TOKEN=tok-keep-me' \
    $'\texport   VLLM_TAG = "v0.99.1" # pinned' \
    'LOADOUT_API_KEY=first' \
    'export LOADOUT_API_KEY=second' \
    '  MCP_ACCEPT_LEGACY_TOKEN=1' \
    'export GF_ADMIN_PASSWORD=old-grafana-pw' \
    '  WEBUI_SECRET_KEY = old-webui-secret' \
    'export GHCR_TOKEN=ghp_oldtoken' \
    'export WORKSTATION_HOST=kovati.test' \
    '  # export COMMENTED_OUT=no' \
    $'CRLF_KEY=crlf-value\r' > "$REPO/docker/.env"
printf 'export LAST_KEY=no-newline' >> "$REPO/docker/.env"
run_in "$WORK/elsewhere" 'y\n\n\n' init-secrets-notty.sh
# the names assigned in docker/.env, one per line, found as the reader finds them
assigned_names() {
    sed -nE 's/^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=.*/\2/p' "$REPO/docker/.env"
}
check "carry-over forms: exits 0"                            rc_is 0
check "carry-over: an export line is kept as written"        grep -Fxq 'export HUGGINGFACE_TOKEN=hf_keep_me' "$REPO/docker/.env"
check "carry-over: an indented line is kept as written"      grep -Fxq '  AUTHENTIK_TOKEN=tok-keep-me' "$REPO/docker/.env"
check "carry-over: tab, export, spaced =, quotes, comment"   grep -Fxq $'\texport   VLLM_TAG = "v0.99.1" # pinned' "$REPO/docker/.env"
check "carry-over: indented MCP_ACCEPT_LEGACY_TOKEN is kept" grep -Fxq '  MCP_ACCEPT_LEGACY_TOKEN=1' "$REPO/docker/.env"
check "carry-over: a CRLF line keeps its CR"                 grep -Fxq $'CRLF_KEY=crlf-value\r' "$REPO/docker/.env"
check "carry-over: a last line without newline is kept"      grep -Fxq 'export LAST_KEY=no-newline' "$REPO/docker/.env"
check "carry-over: a later export line wins over a plain one" bash -c 'grep -Fxq "export LOADOUT_API_KEY=second" "$0" && ! grep -Fxq "LOADOUT_API_KEY=first" "$0"' "$REPO/docker/.env"
check "carry-over: a commented line is not carried"          bash -c '! grep -q COMMENTED_OUT "$0"' "$REPO/docker/.env"
check "carry-over: export/indented generated keys are not"   bash -c '! grep -Eq "old-grafana-pw|old-webui-secret" "$0"' "$REPO/docker/.env"
check "carry-over: no key is assigned twice"                 test -z "$(assigned_names | sort | uniq -d)"
check "carry-over: exported GHCR_TOKEN and host survive"     bash -c 'grep -qx "GHCR_TOKEN=ghp_oldtoken" "$0" && grep -qx "WORKSTATION_HOST=kovati.test" "$0"' "$REPO/docker/.env"
check "carry-over: the kept keys are named"                  out_has 'keeping key.*HUGGINGFACE_TOKEN AUTHENTIK_TOKEN VLLM_TAG LOADOUT_API_KEY MCP_ACCEPT_LEGACY_TOKEN CRLF_KEY LAST_KEY'
check "carry-over: no value is printed"                      bash -c '! grep -Eq "hf_keep_me|tok-keep-me|v0\.99\.1|second|crlf-value|no-newline|ghp_oldtoken|old-grafana-pw" "$0/out" "$0/err"' "$WORK"
# the printed hint, run as written, gives the new password
hint=$(sed -n 's/^ *Show one: *//p' "$WORK/out")
shown=$(cd "$REPO" && eval "$hint")
check "carry-over: the printed hint shows the new password"  bash -c '[[ "$0" =~ ^[0-9a-f]{32}$ ]]' "$shown"

# regenerate over a docker/.env holding <printf format>; [VAR=value...] for the script
regen() {
    fresh_init_repo
    # shellcheck disable=SC2059  # the argument is a printf format (\n, \xc3)
    printf "$1" > "$REPO/docker/.env"
    shift
    cp "$REPO/docker/.env" "$WORK/old.env"
    run_in "$WORK/elsewhere" 'y\n\n\n' init-secrets-notty.sh "$@"
}
has_line() { LC_ALL=C grep -Fxq -- "$1" "$REPO/docker/.env"; }
has_text() { LC_ALL=C grep -Fq -- "$1" "$REPO/docker/.env"; }
lacks_text() { ! has_text "$1"; }
unprinted() { ! LC_ALL=C grep -Eq -- "$1" "$WORK/out" "$WORK/err"; }

# Under a UTF-8 locale (LANG only, as on the host) a stray multibyte lead byte at the
# end of a line must not join it with the next one: `read` swallows the newline.
utf8=(LANG=C.UTF-8 LC_ALL= LC_CTYPE=)
check "utf8: the locale is there (else these cases prove nothing)" \
    env "${utf8[@]}" bash -c 'x=$(printf "\303\251"); [ "${#x}" = 1 ]'
regen '# cl\xe9\nHUGGINGFACE_TOKEN=fake-hf\nAFTER=1\n' "${utf8[@]}"
check "utf8: a comment ending in a lead byte: exits 0"       rc_is 0
check "utf8: ...the key after it is kept"                    has_line 'HUGGINGFACE_TOKEN=fake-hf'
check "utf8: ...and the one after that"                      has_line 'AFTER=1'
regen 'NOTE=fake\xc3\nGF_ADMIN_PASSWORD=fake-old\n' "${utf8[@]}"
check "utf8: a carried line ending in a lead byte is kept"   has_line $'NOTE=fake\xc3'
check "utf8: ...and does not drag the old password along"    lacks_text 'fake-old'
regen 'WEBUI_SECRET_KEY=fake-old\xc3\nVLLM_TAG=v1\n' "${utf8[@]}"
check "utf8: a generated line does not swallow the next key" has_line 'VLLM_TAG=v1'
check "utf8: ...and its old value is gone"                   lacks_text 'fake-old'

# A quoted value over several lines is one entry: carried whole (or dropped whole, for a
# generated key and for the forms not carried), and nothing inside it is taken for a key.
fresh_init_repo
cert=$'export CERT="-----BEGIN fake\n  ZmFrZWJhc2U2NA=\n-----END fake-----" # pinned'
bundle=$'BUNDLE=\'first\nFAKE_INNER=not-a-key\nlast\n\''
escaped=$'  ESCAPED = "a\\"\nINNER_ESC=x\nb\\\\"'
crlf=$'CRLF_BLOCK="a\r\nb"\r'
printf '%s\n' "$cert" "$bundle" "$escaped" "$crlf" \
    $'GF_ADMIN_PASSWORD="fake-old\nINNER_GEN=fake-inner\nfake-old-end"' \
    $'YAML_KEY: "one\nINNER_YAML=two\nthree"' \
    $'dotted.key="one\nINNER_DOT=two\nthree"' \
    'export ONE_LINE="q \"x\" y"' \
    'AFTER=1' > "$REPO/docker/.env"
run_in "$WORK/elsewhere" 'y\n\n\n' init-secrets-notty.sh "${utf8[@]}"
has_block() { [[ "$(cat "$REPO/docker/.env")"$'\n' == *$'\n'"$1"$'\n'* ]]; }
check "multi-line: exits 0"                                  rc_is 0
check "multi-line: an export block is carried verbatim"      has_block "$cert"
check "multi-line: an unprefixed block is carried verbatim"  has_block "$bundle"
check "multi-line: escaped quotes do not close a block"      has_block "$escaped"
check "multi-line: a CRLF block is carried verbatim"         has_block "$crlf"
check "multi-line: escaped quotes on one line"               has_line 'export ONE_LINE="q \"x\" y"'
check "multi-line: the key after the blocks is kept"         has_line 'AFTER=1'
check "multi-line: a generated key's block is dropped whole" bash -c '! grep -Eq "INNER_GEN|fake-old" "$0"' "$REPO/docker/.env"
check "multi-line: nothing inside a KEY: or a.b block is carried" bash -c '! grep -Eq "INNER_YAML|INNER_DOT" "$0"' "$REPO/docker/.env"
check "multi-line: a line inside a block is there once"      bash -c '[ "$(grep -c FAKE_INNER "$0")" = 1 ]' "$REPO/docker/.env"
check "multi-line: only key names are logged"                out_has 'does not generate: CERT BUNDLE ESCAPED CRLF_BLOCK ONE_LINE AFTER$'
check "multi-line: nothing from inside a value is printed"   unprinted 'ZmFrZWJhc2U2NA|INNER|BEGIN fake|not-a-key|fake-old|fake-inner'

regen 'export LAST="a\n\nb"' "${utf8[@]}"
check "multi-line: a block closed on a last line without newline" has_block $'export LAST="a\n\nb"'

# A quote that is never closed: stop before writing anything, naming only the key.
for case in 'BROKEN|A=1\nexport BROKEN="fake-open\nHUGGINGFACE_TOKEN=fake-hf\n' \
            'GF_ADMIN_PASSWORD|GF_ADMIN_PASSWORD=\047fake-open\\\047\nHUGGINGFACE_TOKEN=fake-hf\n'; do
    key=${case%%|*}
    regen "${case#*|}"
    check "unterminated $key: fails"                         rc_nonzero
    check "unterminated $key: says which key"                err_has "value of $key has no closing quote"
    check "unterminated $key: docker/.env is unchanged"      cmp -s "$WORK/old.env" "$REPO/docker/.env"
    check "unterminated $key: no backup, no init.sql"        bash -c '! ls "$0"/docker/.env.bak-* >/dev/null 2>&1 && [ ! -e "$0/configs/postgres/init.sql" ]' "$REPO"
    check "unterminated $key: no value is printed"           unprinted 'fake-open|fake-hf'
done

# A UTF-8 BOM (compose strips it) must not hide the first key, nor move down with it.
regen '\xEF\xBB\xBFHUGGINGFACE_TOKEN=fake-hf\nAFTER=1\n' "${utf8[@]}"
check "bom: exits 0"                                         rc_is 0
check "bom: the first key is carried"                        has_line 'HUGGINGFACE_TOKEN=fake-hf'
check "bom: the BOM is not carried into the new file"        lacks_text $'\xEF\xBB\xBF'
regen '\xEF\xBB\xBFGHCR_TOKEN=fake-ghcr\nGHCR_USER=octo\n'
check "bom: a GHCR_TOKEN on the first line survives"         has_line 'GHCR_TOKEN=fake-ghcr'

regen 'GHCR_TOKEN=fake-real\nGHCR_USER=octo\nNOTES="x\nGHCR_TOKEN=fake-inner\nGHCR_USER=inner\n"\n'
check "block: exits 0"                                       rc_is 0
check "block: GHCR_TOKEN inside a value is not taken"        has_line 'GHCR_TOKEN=fake-real'
check "block: nor is GHCR_USER"                              has_line 'GHCR_USER=octo'

# Compose reads on after a closing quote, so one line can hold two assignments. Carried by
# its first key, the line lost the second (first key generated) or brought the second's old
# value back (second key generated): stop before writing, naming the keys only.
# Only the key that starts the line is named: a later one may be part of a secret.
for case in 'GF_ADMIN_PASSWORD|2|A=1\nGF_ADMIN_PASSWORD="fake-old" VLLM_TAG=fake-tag\n' \
            'VLLM_TAG|1|VLLM_TAG="fake-tag" GF_ADMIN_PASSWORD=fake-old\n' \
            'GF_ADMIN_PASSWORD|1|GF_ADMIN_PASSWORD="fake-old" export VLLM_TAG="fake-tag"\n' \
            'VLLM_TAG|1|VLLM_TAG=\047fake-tag\047GF_ADMIN_PASSWORD="fake-old"\n' \
            'NOTE|2|NOTE="fake-tag\nmore" GF_ADMIN_PASSWORD=fake-old\n' \
            'YAML|1|YAML: "fake-tag" GF_ADMIN_PASSWORD=fake-old\n' \
            'ONE|1|ONE="fake-tag" TWO="fake-start\nfake-end"\n' \
            'ONE|2|ONE="fake-start\nfake-end" TWO="x\ny"\n'; do
    IFS='|' read -r keys at _ <<<"$case"
    case=${case#*|}
    regen "${case#*|}"
    check "two on a line ($keys): fails"                     rc_nonzero
    check "two on a line ($keys): names the first key, line" err_has "one line assigns more than one key \($keys, \(name not shown\)\), line $at "
    check "two on a line ($keys): docker/.env is unchanged"  cmp -s "$WORK/old.env" "$REPO/docker/.env"
    check "two on a line ($keys): no backup, no init.sql"    bash -c '! ls "$0"/docker/.env.bak-* >/dev/null 2>&1 && [ ! -e "$0/configs/postgres/init.sql" ]' "$REPO"
    check "two on a line ($keys): no value is printed"       unprinted 'fake-old|fake-tag|fake-start|fake-end'
done
# an unescaped quote inside a secret makes its tail look like a key: it is not echoed
regen 'HUGGINGFACE_TOKEN="fake"frag=ment"\n'
check "stray quote in a secret: fails"                       rc_nonzero
check "stray quote in a secret: names the line's key"        err_has 'more than one key \(HUGGINGFACE_TOKEN,'
check "stray quote in a secret: its tail is not printed"     unprinted 'frag|ment'
regen 'PW="ab"SEKRETTAIL=zz\n'
check "a tail spelt like a key: fails"                       rc_nonzero
check "a tail spelt like a key: is not printed"              unprinted 'SEKRETTAIL'
regen 'ONE="x" # TWO="z\nFOUR=a FIVE="b\nSIX="c=d E=f"\nAFTER=1\n'
check "one assignment per line: exits 0"                     rc_is 0
check "...a comment after a quoted value is kept"            has_line 'ONE="x" # TWO="z'
check "...so are = in a quoted or unquoted value"            bash -c 'grep -qxF "FOUR=a FIVE=\"b" "$0" && grep -qxF "SIX=\"c=d E=f\"" "$0" && grep -qx AFTER=1 "$0"' "$REPO/docker/.env"

# .gitignore: an entry is not glued onto a last line that has no newline
fresh_init_repo
printf 'node_modules' > "$REPO/.gitignore"
run_in "$WORK/elsewhere" '\n\n' init-secrets-notty.sh
check "gitignore without a final newline: last line intact"  grep -qx 'node_modules' "$REPO/.gitignore"
check "gitignore without a final newline: entry added"       grep -qx 'docker/.env' "$REPO/.gitignore"
check "gitignore: no blank line is added"                    bash -c '! grep -qx "" "$0"' "$REPO/.gitignore"

# The real file (not the /dev/tty-less copy) must run quietly when there is no
# controlling terminal (before, every keystroke read printed a /dev/tty error). setsid drops it; without setsid the check is skipped.
if command -v setsid >/dev/null 2>&1; then
    fresh_init_repo
    : > "$STUB_DOCKER_LOG"; RC=0
    printf '\n\n' | env PATH="$STUB:$PATH" setsid -w bash "$REPO/scripts/init-secrets.sh" > "$WORK/out" 2> "$WORK/err" || RC=$?
    check "real script without a controlling terminal: exits 0" rc_is 0
    check "real script without a terminal: wrote docker/.env"   test -s "$REPO/docker/.env"
    check "real script without a terminal: no /dev/tty errors"  bash -c '! grep -q "/dev/tty" "$0"' "$WORK/err"
else
    echo "  skip real script without a controlling terminal (no setsid)"
fi

# --ensure-jupyter-token: compose.training.yml has no JUPYTER_TOKEN default, so a
# docker/.env without one gets a generated token; nothing else changes and an
# existing value is never rotated.
fresh_init_repo
printf 'FOO=1\nBAR=2' > "$REPO/docker/.env"          # no trailing newline, on purpose
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-jupyter-token
check "ensure-jupyter: no token: exits 0"                    rc_is 0
check "ensure-jupyter: no token: a 32-hex token is added"    grep -Eq '^JUPYTER_TOKEN=[0-9a-f]{32}$' "$REPO/docker/.env"
check "ensure-jupyter: other lines are untouched"            bash -c 'grep -qx FOO=1 "$0" && grep -qx BAR=2 "$0"' "$REPO/docker/.env"
check "ensure-jupyter: the token is not printed"             bash -c '! grep -Eq "[0-9a-f]{32}" "$0/out" "$0/err"' "$WORK"
cp "$REPO/docker/.env" "$WORK/env.before"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-jupyter-token
check "ensure-jupyter: present: exits 0 and changes nothing" bash -c 'cmp -s "$0" "$1"/docker/.env' "$WORK/env.before" "$REPO"
printf 'FOO=1\nJUPYTER_TOKEN=\nBAR=2\n' > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-jupyter-token
check "ensure-jupyter: empty value: filled, one line"        bash -c '[ "$(grep -c "^JUPYTER_TOKEN=" "$0")" = 1 ] && grep -Eq "^JUPYTER_TOKEN=[0-9a-f]{32}$" "$0" && grep -qx BAR=2 "$0"' "$REPO/docker/.env"
printf 'JUPYTER_TOKEN=changeme\n' > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-jupyter-token
check "ensure-jupyter: old 'changeme' is kept but flagged"   bash -c 'grep -qx JUPYTER_TOKEN=changeme "$0/docker/.env"' "$REPO"
check "ensure-jupyter: ...with a warning"                    out_has "old default 'changeme'"
rm -f "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-jupyter-token
check "ensure-jupyter: no docker/.env: fails, creates none"  bash -c '[ "$1" != 0 ] && [ ! -e "$0/docker/.env" ]' "$REPO" "$RC"

# --ensure-langfuse-salt (#197): adds a salt when missing or empty, never replaces one.
fresh_init_repo
printf 'FOO=1\nBAR=2' > "$REPO/docker/.env"          # no trailing newline, on purpose
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-langfuse-salt
check "ensure-langfuse-salt: no salt: exits 0"               rc_is 0
check "ensure-langfuse-salt: a 64-hex salt is added"         grep -Eq '^LANGFUSE_SALT=[0-9a-f]{64}$' "$REPO/docker/.env"
check "ensure-langfuse-salt: other lines are untouched"      bash -c 'grep -qx FOO=1 "$0" && grep -qx BAR=2 "$0"' "$REPO/docker/.env"
check "ensure-langfuse-salt: the salt is not printed"        bash -c '! grep -Eq "[0-9a-f]{64}" "$0/out" "$0/err"' "$WORK"
cp "$REPO/docker/.env" "$WORK/env.before"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-langfuse-salt
check "ensure-langfuse-salt: present: changes nothing"       bash -c 'cmp -s "$0" "$1"/docker/.env' "$WORK/env.before" "$REPO"
printf 'LANGFUSE_SALT=my-existing-salt\nX=1\n' > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-langfuse-salt
check "ensure-langfuse-salt: an existing short salt is never replaced" grep -qx 'LANGFUSE_SALT=my-existing-salt' "$REPO/docker/.env"
printf 'FOO=1\nLANGFUSE_SALT=\nBAR=2\n' > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-langfuse-salt
check "ensure-langfuse-salt: empty value: filled, one line"  bash -c '[ "$(grep -c "^LANGFUSE_SALT=" "$0")" = 1 ] && grep -Eq "^LANGFUSE_SALT=[0-9a-f]{64}$" "$0" && grep -qx BAR=2 "$0"' "$REPO/docker/.env"
rm -f "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-langfuse-salt
check "ensure-langfuse-salt: no docker/.env: fails, creates none" bash -c '[ "$1" != 0 ] && [ ! -e "$0/docker/.env" ]' "$REPO" "$RC"
# a fresh full run generates it, and the generated-keys list knows it (carry-over logic)
fresh_init_repo
run_in "$WORK/elsewhere" '\n\n' init-secrets-notty.sh
check "full run: generates LANGFUSE_SALT"                    grep -Eq '^LANGFUSE_SALT=[0-9a-f]{64}$' "$REPO/docker/.env"
check "full run: LANGFUSE_SALT is written once"              bash -c '[ "$(grep -c "^LANGFUSE_SALT=" "$0")" = 1 ]' "$REPO/docker/.env"
fresh_init_repo

# --ensure-overseer-token (#291): adds OVERSEER_API_TOKEN when missing or empty,
# never replaces one, never prints it, keeps docker/.env's inode and mode.
fresh_init_repo
printf 'FOO=1\nBAR=2' > "$REPO/docker/.env"          # no trailing newline, on purpose
chmod 600 "$REPO/docker/.env"
inode_before=$(ls -i "$REPO/docker/.env" | awk '{print $1}')
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-overseer-token
check "ensure-overseer: no token: exits 0"                   rc_is 0
check "ensure-overseer: a 64-hex token is added, once"       bash -c '[ "$(grep -c "^OVERSEER_API_TOKEN=" "$0")" = 1 ] && grep -Eq "^OVERSEER_API_TOKEN=[0-9a-f]{64}$" "$0"' "$REPO/docker/.env"
check "ensure-overseer: other lines are untouched"           bash -c 'grep -qx FOO=1 "$0" && grep -qx BAR=2 "$0"' "$REPO/docker/.env"
TOKEN=$(sed -n 's/^OVERSEER_API_TOKEN=//p' "$REPO/docker/.env")
check "ensure-overseer: the token is not printed"            bash -c '! grep -q "$1" "$0/out" "$0/err" && ! grep -Eq "[0-9a-f]{64}" "$0/out" "$0/err"' "$WORK" "$TOKEN"
check "ensure-overseer: says how to start the overseer"      out_has 'deploy-phase11.sh'
check "ensure-overseer: same inode (bind-mounted file)"      bash -c '[ "$(ls -i "$0" | awk "{print \$1}")" = "$1" ]' "$REPO/docker/.env" "$inode_before"
check "ensure-overseer: docker/.env stays mode 600"          bash -c '[ "$(stat -c %a "$0" 2>/dev/null || stat -f %Lp "$0")" = 600 ]' "$REPO/docker/.env"
cp "$REPO/docker/.env" "$WORK/env.before"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-overseer-token
check "ensure-overseer: present: exits 0, changes nothing"   bash -c '[ "$2" = 0 ] && cmp -s "$0" "$1"/docker/.env' "$WORK/env.before" "$REPO" "$RC"
check "ensure-overseer: present: says it is already set"     out_has 'OVERSEER_API_TOKEN already set'
check "ensure-overseer: present: the token is not printed"   bash -c '! grep -q "$1" "$0/out" "$0/err"' "$WORK" "$TOKEN"
printf 'OVERSEER_API_TOKEN=my-own-token\nX=1\n' > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-overseer-token
check "ensure-overseer: an existing token is never replaced" grep -qx 'OVERSEER_API_TOKEN=my-own-token' "$REPO/docker/.env"
printf 'FOO=1\nOVERSEER_API_TOKEN=\nBAR=2\n' > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-overseer-token
check "ensure-overseer: empty value: filled, one line"       bash -c '[ "$(grep -c "^OVERSEER_API_TOKEN=" "$0")" = 1 ] && grep -Eq "^OVERSEER_API_TOKEN=[0-9a-f]{64}$" "$0" && grep -qx BAR=2 "$0"' "$REPO/docker/.env"
rm -f "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --ensure-overseer-token
check "ensure-overseer: no docker/.env: fails, creates none" bash -c '[ "$1" != 0 ] && [ ! -e "$0/docker/.env" ]' "$REPO" "$RC"
# The overseer is opt-in: a full run does not turn it on, and a regenerate keeps a token.
fresh_init_repo
run_in "$WORK/elsewhere" '\n\n' init-secrets-notty.sh
check "full run: does not generate OVERSEER_API_TOKEN (opt-in)" bash -c '! grep -q "^OVERSEER_API_TOKEN=" "$0"' "$REPO/docker/.env"
fresh_init_repo
printf '%sOVERSEER_API_TOKEN=keep-this-overseer-token\n' "$OLD_ENV" > "$REPO/docker/.env"
run_in "$WORK/elsewhere" 'y\n\n\n' init-secrets-notty.sh
check "full run over an existing .env: keeps OVERSEER_API_TOKEN" bash -c '[ "$(grep -c "^OVERSEER_API_TOKEN=" "$0")" = 1 ] && grep -qx "OVERSEER_API_TOKEN=keep-this-overseer-token" "$0"' "$REPO/docker/.env"
fresh_init_repo

# --render-postgres-init appends a missing N8N_DB_PASSWORD. One compose already reads from a
# second assignment is used as it is; an empty one there does not stop the append.
pw='LANGFUSE_DB_PASSWORD=aaaaaaaaaaaaaaaaaaaa\nDIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb\n'
fresh_init_repo
# shellcheck disable=SC2059
printf "${pw}A=\"x\" N8N_DB_PASSWORD=fake-second-assignment\n" > "$REPO/docker/.env"
cp "$REPO/docker/.env" "$WORK/env.before"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "render: N8N_DB_PASSWORD as a second assignment: exits 0" rc_is 0
check "render: ...docker/.env is byte-identical"               cmp -s "$WORK/env.before" "$REPO/docker/.env"
check "render: ...init.sql gets compose's value, unprinted"    bash -c 'grep -q "fake-second-assignment" "$0/configs/postgres/init.sql" && ! grep -q fake-second "$1/out" "$1/err"' "$REPO" "$WORK"
rm -f "$REPO/configs/postgres/init.sql"
# shellcheck disable=SC2059
printf "${pw}A=\"x\" N8N_DB_PASSWORD=\n" > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "render: an empty second assignment: appends"            bash -c '[ "$0" = 0 ] && grep -qxF "A=\"x\" N8N_DB_PASSWORD=" "$1" && tail -n 1 "$1" | grep -Eq "^N8N_DB_PASSWORD=[0-9a-f]{32}$"' "$RC" "$REPO/docker/.env"
rm -f "$REPO/configs/postgres/init.sql"
# shellcheck disable=SC2059
printf "${pw}A=\"fake-open\n" > "$REPO/docker/.env"
cp "$REPO/docker/.env" "$WORK/env.before"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "render: an unclosed quote: exits 4, nothing written"    bash -c '[ "$0" = 4 ] && cmp -s "$1" "$2" && [ ! -e "$3" ]' "$RC" "$WORK/env.before" "$REPO/docker/.env" "$REPO/configs/postgres/init.sql"
printf 'LANGFUSE_DB_PASSWORD=aaaaaaaaaaaaaaaaaaaa\nDIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb\nN8N_DB_PASSWORD="" A=1\n' > "$REPO/docker/.env"
rm -f "$REPO/configs/postgres/init.sql"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "render: an empty one on a combined line: appends"       bash -c '[ "$0" = 0 ] && grep -qxF "N8N_DB_PASSWORD=\"\" A=1" "$1" && grep -Eq "^N8N_DB_PASSWORD=[0-9a-f]{32}$" "$1"' "$RC" "$REPO/docker/.env"
# a reference that gives compose nothing is an empty value; one that gives a password is it
rm -f "$REPO/configs/postgres/init.sql"
# shellcheck disable=SC2059
printf "${pw}N8N_DB_PASSWORD: \${NOPE}\n" > "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "render: a reference to an unset variable: appends"      bash -c '[ "$0" = 0 ] && tail -n 1 "$1" | grep -Eq "^N8N_DB_PASSWORD=[0-9a-f]{32}$"' "$RC" "$REPO/docker/.env"
rm -f "$REPO/configs/postgres/init.sql"
# shellcheck disable=SC2059
printf "${pw}SRC=fake-referenced-password\nN8N_DB_PASSWORD: \${SRC}\n" > "$REPO/docker/.env"
cp "$REPO/docker/.env" "$WORK/env.before"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "render: a reference to a set variable: exits 0"         rc_is 0
check "render: ...docker/.env is byte-identical"               cmp -s "$WORK/env.before" "$REPO/docker/.env"
check "render: ...init.sql gets what compose reads, unprinted" bash -c 'grep -q "fake-referenced-password" "$0/configs/postgres/init.sql" && ! grep -q fake-ref "$1/out" "$1/err"' "$REPO" "$WORK"
# one only compose reads that init.sql cannot take does not stop the deploy: a new one is
# added after it, as for a missing one
for row in 'a short KEY: line|N8N_DB_PASSWORD: fake-short\n' \
           'a short second assignment|A="x" N8N_DB_PASSWORD=fake-short\n' \
           'a value over several lines|N8N_DB_PASSWORD: "fake-short\nfake-rest-of-the-value"\n' \
           'a shell variable|N8N_DB_PASSWORD: ${SHLVL}\n'; do
    rm -f "$REPO/configs/postgres/init.sql"
    # shellcheck disable=SC2059
    printf "${pw}${row#*|}" > "$REPO/docker/.env"
    cp "$REPO/docker/.env" "$WORK/env.before"
    run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
    check "render, ${row%%|*}: exits 0"                          rc_is 0
    check "render, ${row%%|*}: the earlier lines are intact"     bash -c 'head -c "$(stat -c %s "$0")" "$1" | cmp -s - "$0"' "$WORK/env.before" "$REPO/docker/.env"
    check "render, ${row%%|*}: a new password is the last line"  bash -c 'tail -n 1 "$0" | grep -Eqx "N8N_DB_PASSWORD=[0-9a-f]{32}"' "$REPO/docker/.env"
    check "render, ${row%%|*}: init.sql gets it"                 bash -c 'grep -qF "$(tail -n 1 "$0" | cut -d= -f2)" "$1"' "$REPO/docker/.env" "$REPO/configs/postgres/init.sql"
    check "render, ${row%%|*}: no value is printed"              bash -c '! grep -Eq "fake-short|[0-9a-f]{32}" "$0/out" "$0/err"' "$WORK"
done

# A failed write of init.sql is not "rendered". The template is padded and files are
# limited to 16 KiB, as on a disk that fills up after docker/.env was written.
cp "$REPO/configs/postgres/init.sql.template" "$WORK/template.orig"
{ cat "$WORK/template.orig"; printf -- '-- %02000d\n' {1..20}; } > "$REPO/configs/postgres/init.sql.template"
printf '#!/usr/bin/env bash\ntrap "" XFSZ\nulimit -f 16\nexec bash "%s/scripts/init-secrets-notty.sh" "$@"\n' "$REPO" > "$REPO/scripts/init-secrets-full.sh"
no_leftover() { ! compgen -G "$REPO/configs/postgres/.init.sql.*" >/dev/null; }
fresh_init_repo
run_in "$WORK/elsewhere" '\n\n' init-secrets-full.sh
check "full disk, full run: docker/.env was written"         grep -Eqx 'DIFY_DB_PASSWORD=[0-9a-f]{32}' "$REPO/docker/.env"
check "full disk, full run: exits 1"                         rc_is 1
check "full disk, full run: init.sql is not called rendered" bash -c '! grep -q "init.sql rendered" "$0"' "$WORK/out"
check "full disk, full run: no init.sql, nothing left over"  bash -c '[ ! -e "$0/configs/postgres/init.sql" ]' "$REPO"
check "full disk, full run: no temporary file left"          no_leftover
check "full disk, full run: says what to run next"           err_has 'init-secrets.sh --render-postgres-init --force'
check "full disk, full run: ...the SearXNG settings too"     err_has 'init-secrets.sh --render-searxng'
check "full disk, full run: ...and the roles of an existing database" err_has 'docs/runbooks/rotate-postgres-passwords.md'
cp "$REPO/docker/.env" "$WORK/env.before"
run_in "$WORK/elsewhere" '' init-secrets-full.sh --render-postgres-init
check "full disk, render only: exits 1 and says so"          bash -c '[ "$0" = 1 ] && grep -q "could not write configs/postgres/init.sql" "$1"' "$RC" "$WORK/err"
check "full disk, render only: no temporary file left"       no_leftover
echo "-- old" > "$REPO/configs/postgres/init.sql"
run_in "$WORK/elsewhere" '' init-secrets-full.sh --render-postgres-init --force
check "full disk: an existing init.sql is left as it was"    bash -c '[ "$0" = 1 ] && [ "$(cat "$1")" = "-- old" ]' "$RC" "$REPO/configs/postgres/init.sql"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init --force
check "with space again, the advised command renders it"     bash -c '[ "$0" = 0 ] && grep -qF "$(sed -n "s/^DIFY_DB_PASSWORD=//p" "$1")" "$2"' "$RC" "$REPO/docker/.env" "$REPO/configs/postgres/init.sql"
check "  with the secrets already in docker/.env"            cmp -s "$WORK/env.before" "$REPO/docker/.env"
cp "$WORK/template.orig" "$REPO/configs/postgres/init.sql.template"
rm -f "$REPO/scripts/init-secrets-full.sh"
for cmd in mv mktemp; do   # a step that fails otherwise, such as in a folder that is read-only
    fresh_init_repo
    cp "$WORK/env.before" "$REPO/docker/.env"
    printf '#!/usr/bin/env bash\ncase "$*" in *init.sql*) exit 1 ;; esac\nexec %s "$@"\n' "$(command -v $cmd)" > "$STUB/$cmd"
    chmod +x "$STUB/$cmd"
    run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
    rm -f "$STUB/$cmd"
    check "$cmd of init.sql fails: exits 1 and says so"      bash -c '[ "$0" = 1 ] && grep -q "configs/postgres/init.sql" "$1"' "$RC" "$WORK/err"
    check "$cmd of init.sql fails: no temporary file left"   no_leftover
done

# A directory where a rendered file belongs (Docker's bind-mount of a missing file).
fresh_init_repo
printf 'LANGFUSE_DB_PASSWORD=aaaaaaaaaaaaaaaaaaaa\nDIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb\nN8N_DB_PASSWORD=cccccccccccccccccccc\n' > "$REPO/docker/.env"
mkdir "$REPO/configs/postgres/init.sql"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "init.sql is a directory: render fails"                rc_nonzero
check "init.sql is a directory: says so and how to fix it"   err_has 'is a directory.*|sudo rmdir'
# "run this again" would mean new secrets when it was the full run
check "init.sql is a directory: names the command to run"    err_has 'init-secrets.sh --render-postgres-init$'
check "init.sql is a directory: nothing is moved inside it"  bash -c '[ -z "$(ls -A "$0")" ]' "$REPO/configs/postgres/init.sql"
rmdir "$REPO/configs/postgres/init.sql"
mkdir "$REPO/configs/searxng/settings.yml"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-searxng
check "settings.yml is a directory: render fails"            rc_nonzero
check "settings.yml is a directory: names the command to run" err_has 'init-secrets.sh --render-searxng$'
check "settings.yml is a directory: nothing moved inside it" bash -c '[ -z "$(ls -A "$0")" ]' "$REPO/configs/searxng/settings.yml"
rmdir "$REPO/configs/searxng/settings.yml"
run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
check "missing init.sql: renders a regular file"             bash -c '[ -f "$0" ] && [ ! -d "$0" ]' "$REPO/configs/postgres/init.sql"
fresh_init_repo

# --render-postgres-init adds a missing N8N_DB_PASSWORD on a line of its own, also
# when docker/.env has no newline at the end (follow-up to #499).
two_db_keys=$'LANGFUSE_DB_PASSWORD=aaaaaaaaaaaaaaaaaaaa\nDIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb'
for ending in '' $'\n'; do
    case "$ending" in '') label="no final newline" ;; *) label="final newline" ;; esac
    fresh_init_repo
    printf '%s%s' "$two_db_keys" "$ending" > "$REPO/docker/.env"
    run_in "$WORK/elsewhere" '' init-secrets-notty.sh --render-postgres-init
    check "render, $label: exits 0"                          rc_is 0
    check "render, $label: the old lines are intact"         bash -c '[ "$(head -n 2 "$0")" = "$1" ]' "$REPO/docker/.env" "$two_db_keys"
    check "render, $label: N8N_DB_PASSWORD on its own line"  grep -Eqx 'N8N_DB_PASSWORD=[0-9a-f]{32}' "$REPO/docker/.env"
    check "render, $label: three lines, no blank one"        bash -c '[ "$(wc -l < "$0")" = 3 ] && ! grep -qx "" "$0"' "$REPO/docker/.env"
done
fresh_init_repo

# ══ docker output piped into grep -q / head under pipefail ════════════════════
# `docker ... | grep -q pat` under `set -o pipefail` fails when grep exits on the
# first match and docker then dies of SIGPIPE before it has written everything:
# a running container "is not running", a service "is not defined". Scripts use
# container_running / output_has (scripts/lib/loadout-state.sh), which capture
# the output first.
echo "pipefail: capture-then-grep"
# Each case runs in a subshell with pipefail on and the real helper sourced.
oh()  ( set -o pipefail; source "$REAL_ROOT/scripts/lib/loadout-state.sh"; output_has "$@" )
not() { ! "$@"; }
check "output_has: match in very long output (no SIGPIPE)"   oh '^1$' seq 1 400000
check "output_has: no match is false"                        not oh nomatch seq 1 10
check "output_has: a failing command is false even if it printed a match" \
    not oh x bash -c 'echo x; exit 3'
check "output_has: a pattern starting with - is not an option" oh -x echo "a -x b"
check "output_has: basic regex like grep -q"                 oh 'n8n.*data' echo "n8n-data"

# Lint: no `docker ... | grep -q*` / `| head` in a script that enables pipefail,
# nor in scripts/lib (sourced by them). Comments are ignored.
pipefail_docker_pipes() { # <file>...: offending "file:line:text"
    local f
    for f in "$@"; do
        grep -qE 'set .*pipefail' "$f" 2>/dev/null || [[ "$f" == */scripts/lib/* ]] || continue
        grep -nE '^[^#]*\bdocker[[:space:]][^#]*\|[[:space:]]*(grep[[:space:]]+-[A-Za-z]*q|head)\b' "$f" | sed "s|^|$f:|"
    done || true
}
empty() { [ -z "$("$@")" ]; }
LINT_FILES=$(find "$REAL_ROOT/scripts" "$REAL_ROOT/configs" -name '*.sh' -not -path '*/tests/*' | sort)
# shellcheck disable=SC2086
check "no docker|grep -q / docker|head in pipefail scripts" empty pipefail_docker_pipes $LINT_FILES
printf '#!/bin/bash\nset -euo pipefail\nif docker ps | grep -q x; then :; fi\n' > "$WORK/lint-bad.sh"
printf '#!/bin/bash\nset -e\nif docker ps | grep -q x; then :; fi\n' > "$WORK/lint-nopipefail.sh"
printf '#!/bin/bash\nset -euo pipefail\n# docker ps | grep -q x\nif container_running x; then :; fi\n' > "$WORK/lint-ok.sh"
check "lint: flags docker|grep -q under pipefail"            not empty pipefail_docker_pipes "$WORK/lint-bad.sh"
check "lint: ignores a script without pipefail"              empty pipefail_docker_pipes "$WORK/lint-nopipefail.sh"
check "lint: ignores comments and the helper"                empty pipefail_docker_pipes "$WORK/lint-ok.sh"

# ══ systemd ExecStop ══════════════════════════════════════════════════════════
echo "systemd units"
# check_unit <file>: one single-project `down --profile '*'` per compose file, or
# `stop` for a stack that holds a database: `down` would remove the database
# container and the next start would recreate it from the new image (#406).
unit_stop_lines() { grep '^ExecStop=' "$1"; }
unit_ok() {
    local unit=$1 line n_expected got want
    n_expected=$(echo "$COMPOSE_FILES" | wc -l | tr -d ' ')
    [ "$(unit_stop_lines "$unit" | wc -l | tr -d ' ')" = "$n_expected" ] || return 1
    while IFS= read -r line; do
        [ "$(grep -o ' -f ' <<< "$line" | wc -l | tr -d ' ')" = 1 ] || return 1   # one project per down
        local file verb=down
        file=$(grep -o 'compose\.[a-z]*\.yml' <<< "$line")
        [[ "$DB_SERVICES" == *" $file:"* ]] && verb=stop
        [[ "$line" == *" --profile '*' $verb" ]] || return 1
    done < <(unit_stop_lines "$unit")
    got=$(unit_stop_lines "$unit" | grep -o 'compose\.[a-z]*\.yml' | sort)
    want=$(echo "$COMPOSE_FILES" | sort)
    [ "$got" = "$want" ]
}
unit_tolerates_failure() { ! grep -qv '^ExecStop=-' < <(unit_stop_lines "$1"); }
unit_no_merge() { ! grep -E -q ' -f .* -f ' < <(unit_stop_lines "$1"); }
unit_stop_timeout_ok() { local t; t=$(sed -n 's/^TimeoutStopSec=//p' "$1"); [ "${t:-0}" -ge 240 ]; }

# The committed unit is a template (#279): placeholders, no one machine's home dir.
TEMPLATE="$REAL_ROOT/configs/systemd/ai-workstation.service.in"
check "unit template: one down --profile '*' per stack (stop for database stacks)" unit_ok "$TEMPLATE"
check "unit template: no ExecStop merges projects"          unit_no_merge "$TEMPLATE"
check "unit template: one failure does not skip the rest"   unit_tolerates_failure "$TEMPLATE"
check "unit template: TimeoutStopSec fits 12 downs"         unit_stop_timeout_ok "$TEMPLATE"
check "unit template: no hard-coded home directory or user" bash -c '! grep -v "^#" "$0" | grep -Eq "/home/|^User=[a-z]"' "$TEMPLATE"
check "unit template: paths and user are placeholders"      bash -c 'grep -qx "User=@USER@" "$0" && grep -qx "WorkingDirectory=@PROJECT_DIR@" "$0" && grep -qx "ExecStart=@PROJECT_DIR@/scripts/start-all.sh" "$0"' "$TEMPLATE"
check "unit template: RequiresMountsFor=/data in [Unit]"    bash -c 'sed -n "/^\[Unit\]/,/^\[/p" "$0" | grep -qx "RequiresMountsFor=/data"' "$TEMPLATE"
check "no installable copy of the unit is committed"        test ! -e "$REAL_ROOT/configs/systemd/ai-workstation.service"

: > "$WORK/systemctl.log"
run_in "$WORK/elsewhere" '' setup-systemd-service.sh SUDO_USER=opsuser
GEN="$WORK/systemd/ai-workstation.service"
check "setup-systemd-service.sh (stubbed) exits 0"           rc_is 0
check "generated unit exists"                                test -s "$GEN"
check "generated unit: one down --profile '*' per stack (stop for database stacks)" unit_ok "$GEN"
check "generated unit: no ExecStop merges projects"          unit_no_merge "$GEN"
check "generated unit: one failure does not skip the rest"   unit_tolerates_failure "$GEN"
check "generated unit: TimeoutStopSec fits 12 downs"         unit_stop_timeout_ok "$GEN"
check "generated unit: paths point at the project dir"       grep -q "^ExecStop=-docker compose -f $REPO/docker/compose.storage.yml --profile '\*' stop$" "$GEN"
check "generated unit: ExecStart and WorkingDirectory too"   bash -c 'grep -qx "ExecStart=$1/scripts/start-all.sh" "$0" && grep -qx "WorkingDirectory=$1" "$0"' "$GEN" "$REPO"
check "generated unit: runs as the sudo user"                grep -qx 'User=opsuser' "$GEN"
check "generated unit: no placeholder left"                  bash -c '! grep -q "@[A-Z_]*@" "$0"' "$GEN"
check "generated unit: RequiresMountsFor=/data in [Unit]"    bash -c 'sed -n "/^\[Unit\]/,/^\[/p" "$0" | grep -qx "RequiresMountsFor=/data"' "$GEN"
check "generated unit: same lines as the template, filled in" bash -c 'diff <(grep -v "^#" "$0" | grep . ) <(sed -e "1,/^\[Unit\]/{/^\[Unit\]/!d;}" -e "s|@PROJECT_DIR@|$2|g" -e "s|@USER@|opsuser|g" "$1" | grep -v "^#" | grep .)' "$GEN" "$TEMPLATE" "$REPO"
check "healthcheck timer is enabled"                         grep -qx 'enable --now ai-workstation-healthcheck.timer' "$WORK/systemctl.log"
check "healthcheck timer is enabled after daemon-reload"     bash -c 'grep -n . "$0" | grep -E ":(daemon-reload|enable --now ai-workstation-healthcheck.timer)$" | cut -d: -f2- | tr "\n" "," | grep -q "^daemon-reload,enable --now ai-workstation-healthcheck.timer,$"' "$WORK/systemctl.log"
check "healthcheck service has no [Install] (the timer starts it)" bash -c '! grep -q "^\[Install\]" "$0"' "$WORK/systemd/ai-workstation-healthcheck.service"
# a oneshot has no start limit of its own: a hung run would stop every later one
check "healthcheck service: a time limit on its run"         bash -c 'sed -n "/^\[Service\]/,\$p" "$0" | grep -qx "TimeoutStartSec=900"' "$WORK/systemd/ai-workstation-healthcheck.service"
check "the backup time shown is the installed timer's (not a fixed one)" bash -c 'grep -q "Backup will run daily at the installed time shown above" "$0" && ! grep -q "2 AM" "$0"' "$WORK/out"
rm -f "$WORK/systemd"/*; : > "$WORK/systemctl.log"
printf '#!/usr/bin/env bash\nexit 1\n' > "$REPO/scripts/install-backup-timer.sh"
run_in "$WORK/elsewhere" '' setup-systemd-service.sh SUDO_USER=opsuser
check "the backup timer is refused: the setup fails"         bash -c '[ "$RC" != 0 ]'
check "...and has written and enabled nothing"               bash -c '[ -z "$(ls -A "$0")" ] && [ ! -s "$1" ]' "$WORK/systemd" "$WORK/systemctl.log"
printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/install-backup-timer.sh"
cp "$REPO/configs/systemd/ai-workstation.service.in" "$WORK/template.bak"
printf 'Environment=X=@UNKNOWN@\n' >> "$REPO/configs/systemd/ai-workstation.service.in"
run_in "$WORK/elsewhere" '' setup-systemd-service.sh SUDO_USER=opsuser
check "an unfilled placeholder fails the setup"              bash -c '[ "$RC" != 0 ] && grep -q "Unfilled placeholder.*@UNKNOWN@" "$0"' "$WORK/err"
cp "$WORK/template.bak" "$REPO/configs/systemd/ai-workstation.service.in"

# ══ n8n key cleanup (lib) ═════════════════════════════════════════════════════
echo "n8n key cleanup"
N8N_CFG="$WORK/n8n-config"
N8N_ENVF="$WORK/n8n.env"
n8n_case() { # n8n_case <config-json-or-empty> <env contents>
    rm -f "$N8N_ENVF"* "$N8N_CFG"
    [ -n "$1" ] && printf '%s' "$1" > "$N8N_CFG"
    printf '%s' "$2" > "$N8N_ENVF"
    [ -f "$N8N_CFG" ] && cp "$N8N_CFG" "$WORK/n8n-config.orig"
    ( N8N_CONFIG_FILE="$N8N_CFG"; source "$REAL_ROOT/scripts/lib/n8n-key.sh"; n8n_retire_env_key "$N8N_ENVF" ) \
        > "$WORK/out" 2> "$WORK/err"
    RC=$?
}
n8n_case '{"encryptionKey":"abc123"}' $'A=1\nN8N_ENCRYPTION_KEY=abc123\nB=2\n'
check "same key in the file: .env line is removed"           bash -c '! grep -q N8N_ENCRYPTION_KEY "$0" && grep -q "^A=1" "$0" && grep -q "^B=2" "$0"' "$N8N_ENVF"
check "same key in the file: config file is untouched"       cmp -s "$N8N_CFG" "$WORK/n8n-config.orig"
check "same key in the file: .env is backed up first"        bash -c 'grep -q N8N_ENCRYPTION_KEY "$0".bak-*' "$N8N_ENVF"
check "same key in the file: the backup is mode 600"         bash -c '[ "$(stat -c %a "$0".bak-* 2>/dev/null || stat -f %Lp "$0".bak-*)" = 600 ]' "$N8N_ENVF"
# docker/.env is a single-file bind mount in loadout-manager: same inode afterwards.
rm -f "$N8N_ENVF"* "$N8N_CFG"; printf '{"encryptionKey":"abc123"}' > "$N8N_CFG"
printf 'A=1\nN8N_ENCRYPTION_KEY=abc123\n' > "$N8N_ENVF"; chmod 640 "$N8N_ENVF"
INO_BEFORE=$(stat -c %i "$N8N_ENVF")
( N8N_CONFIG_FILE="$N8N_CFG"; source "$REAL_ROOT/scripts/lib/n8n-key.sh"; n8n_retire_env_key "$N8N_ENVF" ) > /dev/null 2>&1
check "the .env keeps its inode and mode (bind mount)"       bash -c '[ "$(stat -c %i "$0")" = "$1" ] && [ "$(stat -c %a "$0")" = 640 ] && ! grep -q N8N_ENCRYPTION_KEY "$0"' "$N8N_ENVF" "$INO_BEFORE"

n8n_case $'{\n  "encryptionKey": "filekey"\n}\n' $'N8N_ENCRYPTION_KEY="envkey"\n'
check "different key: config file is untouched"              cmp -s "$N8N_CFG" "$WORK/n8n-config.orig"
check "different key: warns that it differs"                 err_has 'DIFFERS'
check "different key: the old value stays in the backup"     bash -c 'grep -q envkey "$0".bak-*' "$N8N_ENVF"

n8n_case '' $'N8N_ENCRYPTION_KEY=only-copy\n'
check "no config file: the .env line is kept"                grep -q '^N8N_ENCRYPTION_KEY=only-copy' "$N8N_ENVF"
check "no config file: nothing is created or backed up"      bash -c '[ ! -e "$0" ] && ! ls "$1".bak-* >/dev/null 2>&1' "$N8N_CFG" "$N8N_ENVF"
check "no config file: says why on stderr"                   err_has 'Keeping the .env line'

n8n_case '{"something":"else"}' $'N8N_ENCRYPTION_KEY=only-copy\n'
check "config without a key: the .env line is kept"          grep -q '^N8N_ENCRYPTION_KEY=only-copy' "$N8N_ENVF"
check "config without a key: config is untouched"            cmp -s "$N8N_CFG" "$WORK/n8n-config.orig"

n8n_case '{"encryptionKey":"abc"}' $'A=1\n'
check "no N8N_ENCRYPTION_KEY in .env: nothing happens"       bash -c '[ "$(cat "$0")" = "A=1" ] && ! ls "$0".bak-* >/dev/null 2>&1' "$N8N_ENVF"
check "never fails the caller (set -e safe)"                 rc_is 0

# ══ deploy-phase13.sh ═════════════════════════════════════════════════════════
echo "deploy-phase13.sh"
printf 'X=1\n' > "$REPO/docker/.env"
# The Authentik stack is up after `compose up` (phase 13 now fails when it is not, #291).
export STUB_PS="authentik authentik-worker authentik-postgres authentik-redis"
run_in "$WORK/elsewhere" '' deploy-phase13.sh
check "runs from another cwd: exits 0"                       rc_is 0
check "finds docker/.env from another cwd"                   out_has 'docker/.env present'
check "auth stack is started with an absolute compose path"  log_has "compose -f $REPO/docker/compose.auth.yml up -d"
check "caddy is started with an absolute compose path"       log_has "compose -f $REPO/docker/compose.caddy.yml up -d"
check "no cwd-relative compose path remains"                 bash -c '! grep -Eq "compose -f docker/" "$0"' "$STUB_DOCKER_LOG"
# A running caddy from another compose project is reported, not fatal (the step is
# documented as non-fatal), and is not removed.
run_in "$WORK/elsewhere" '' deploy-phase13.sh STUB_ORPHANS="caddy:other-project:true" DEPLOY_WARNINGS_FILE="$WORK/warnings13"
check "a Caddy that was not started is noted for deploy-all.sh" grep -q "Caddy not (re)started" "$WORK/warnings13"
check "foreign running caddy: the phase still exits 0"       rc_is 0
check "foreign running caddy: it is not removed"             bash -c '! grep -q "docker rm" "$STUB_DOCKER_LOG"'
check "foreign running caddy: the refusal is shown"          err_has 'REFUSING to remove running container caddy'
check "foreign running caddy: the phase says Caddy was not started" out_has 'Caddy not \(re\)started'
check "foreign running caddy: caddy is not brought up"       bash -c '! grep -q "compose.caddy.yml up" "$STUB_DOCKER_LOG"'
check "foreign running caddy: Authentik was already started" log_has 'compose.auth.yml up -d'
w13="$WORK/warnings13b"
rm -f "$w13"
run_in "$WORK/elsewhere" '' deploy-phase13.sh STUB_FAIL_UP=compose.caddy.yml DEPLOY_WARNINGS_FILE="$w13"
check "Caddy does not start: the phase still exits 0"        rc_is 0
check "Caddy does not start: noted for deploy-all.sh"        grep -q "Caddy failed to start" "$w13"
rm -f "$w13"
run_in "$WORK/elsewhere" '' deploy-phase13.sh STUB_PS="$STUB_PS caddy" STUB_FAIL_RELOAD=1 DEPLOY_WARNINGS_FILE="$w13"
check "Caddy reload fails: the phase still exits 0"          rc_is 0
check "Caddy reload fails: noted for deploy-all.sh"          grep -q "Caddy reload failed" "$w13"
rm -f "$w13"
run_in "$WORK/elsewhere" '' deploy-phase13.sh STUB_DRIFT=1 STUB_ORPHANS="authentik-postgres:ai-auth-stack:true" DEPLOY_WARNINGS_FILE="$w13"
check "a database left as it was: exits 0"                   rc_is 0
check "a database left as it was: noted for deploy-all.sh"   grep -q "update by hand.*: authentik-postgres$" "$w13"
run_in "$WORK/elsewhere" '' deploy-phase13.sh STUB_PS="authentik authentik-postgres authentik-redis"
check "authentik-worker not running: the phase fails (#291)" rc_nonzero
check "authentik-worker not running: it is named"            out_has 'authentik-worker not running'
check "the ufw advice points at setup-ufw.sh (#291)"         bash -c '! grep -q "sudo ufw enable" "$0" && grep -q "setup-ufw.sh" "$0"' "$REPO/scripts/deploy-phase13.sh"
check "PGDATA is not chmod-ed recursively (#291)"            bash -c '! grep -q "chmod -R 755 .*authentik" "$0"' "$REPO/scripts/deploy-phase13.sh"
unset STUB_PS
rm -f "$REPO/docker/.env"
run_in "$WORK/elsewhere" '' deploy-phase13.sh
check "missing docker/.env is reported from any cwd"         rc_nonzero
check "missing docker/.env: says to run init-secrets.sh"     out_has 'init-secrets.sh first'

# ══ update-system.sh ══════════════════════════════════════════════════════════
echo "update-system.sh"
run_in "$REPO" '' update-system.sh images compose.webui.yml
check "images: exits 0"                                      rc_is 0
check "images: points at /activate for GPU services"         out_has 'activate/<active-profile>'
check "images: no longer advises a bare up -d --force-recreate" bash -c '! grep -q "up -d --force-recreate" "$0" "$1"' "$WORK/out" "$WORK/err"

# `driver`: needs a "yes", a backup script, apt (via sudo stub).
RESUME="$REPO/scripts/.resume-loadout"
driver_run() { rm -f "$RESUME"; driver_keep "$@"; }
driver_keep() { run_in "$REPO" 'yes\n' update-system.sh driver 590 LOADOUT_STATE_FILE="$WORK/no-such-state.json" "$@"; }
driver_run
check "driver: stops inference with --profile '*'"           log_has "compose -f $REPO/docker/compose.inference.yml --profile \\* down"
check "driver: stops training with --profile '*'"            log_has "compose -f $REPO/docker/compose.training.yml --profile \\* down"
check "driver: installs the driver"                          log_has 'sudo apt install -y nvidia-driver-590'
check "driver: no stderr redirect hides a compose error"     bash -c '! grep -E "compose.*down.*2>/dev/null" "$0"' "$REPO/scripts/update-system.sh"
check "driver: also stops studio and voice (ComfyUI, InvokeAI, whisper)" bash -c 'grep -q "compose.studio.yml --profile \* down" "$0" && grep -q "compose.voice.yml --profile \* down" "$0"' "$STUB_DOCKER_LOG"
check "driver: stops the loadout manager first"              log_has 'curl POST /stop auth=no'
check "driver: exits 0 and reboots when everything stopped"  bash -c '[ "$RC" = 0 ] && grep -q "^sudo reboot" "$STUB_DOCKER_LOG"'

# The /stop call carries the API key (env or docker/.env) and a refusal counts.
driver_run LOADOUT_API_KEY=k-from-env
check "driver: /stop sends the API key from the environment" log_has 'curl POST /stop auth=yes'
printf 'FOO=1\nLOADOUT_API_KEY=k-from-dotenv\n' > "$REPO/docker/.env"
driver_run
check "driver: /stop sends the API key from docker/.env"     log_has 'curl POST /stop auth=yes'
check "driver: the key is never printed"                     bash -c '! grep -q "k-from" "$WORK/out" "$WORK/err" "$STUB_DOCKER_LOG"'
rm -f "$REPO/docker/.env"

driver_run STUB_STOP_CODE=401
check "driver: /stop 401 aborts before apt"                  bash -c '[ "$RC" != 0 ] && ! grep -Eq "^sudo (apt|reboot)" "$STUB_DOCKER_LOG"'
check "driver: /stop 401 is reported with its answer"        err_has 'POST /stop failed \(HTTP 401'
check "driver: /stop 401 says nothing was installed"         err_has 'nothing was installed'
check "driver: /stop 401: the compose stacks are still brought down" log_has 'compose.inference.yml --profile \* down'
driver_run STUB_STOP_CODE=502 --force
check "driver: --force installs despite a failed /stop"      bash -c '[ "$RC" = 0 ] && grep -q "^sudo apt install -y nvidia-driver-590" "$STUB_DOCKER_LOG"'
check "driver: --force warns about it"                       out_has '--force: installing the driver although'
driver_run STUB_STOP_STATUS='{"active_profile": "inference-4gpu", "switching": false, "last_error": "Stop failed: compose.inference.yml: timed out"}'
check "driver: a stop that fails after being accepted aborts before apt" bash -c '[ "$RC" != 0 ] && ! grep -Eq "^sudo (apt|reboot)" "$STUB_DOCKER_LOG"'
check "driver: ...and reports the manager's last_error"     err_has 'stop failed: Stop failed: compose.inference.yml: timed out'
driver_run STUB_STOP_STATUS='{"active_profile": "inference-4gpu", "switching": true, "last_error": null}' LOADOUT_STOP_WAIT=4
check "driver: a stop that never finishes aborts before apt" bash -c '[ "$RC" != 0 ] && ! grep -Eq "^sudo (apt|reboot)" "$STUB_DOCKER_LOG"'
check "driver: ...and says it did not finish"                err_has 'did not report it finished within 4s'
driver_run STUB_STOP_STATUS='{"active_profile": "inference-4gpu", "switching": true, "last_error": null}' LOADOUT_STOP_WAIT=soon
check "driver: a LOADOUT_STOP_WAIT that is a word: the default" err_has 'did not report it finished within 420s'
check "driver: ...with a warning"                            err_has 'LOADOUT_STOP_WAIT is not a number'
check "driver: ...and the compose stacks are still brought down" log_has 'compose.inference.yml --profile \* down'
driver_run STUB_STOP_UNREACH=1
check "driver: manager not running is only a warning"        bash -c '[ "$RC" = 0 ] && grep -q "^sudo apt install" "$STUB_DOCKER_LOG"'
check "driver: ...and says so"                               out_has 'Loadout Manager not reachable'

driver_run STUB_FAIL_DOWN="compose.inference.yml"
check "driver: a failed down shows the compose error"        err_has 'stub: compose down failed for compose.inference.yml'
check "driver: a failed down aborts before apt and reboot"   bash -c '[ "$RC" != 0 ] && ! grep -Eq "^sudo (apt|reboot)" "$STUB_DOCKER_LOG"'
check "driver: a failed down names the stack"                err_has 'compose.inference.yml: down failed'
check "driver: training is still stopped after that failure" log_has 'compose.training.yml --profile \* down'
check "driver: studio and voice too"                         bash -c 'grep -q "compose.studio.yml --profile \* down" "$0" && grep -q "compose.voice.yml --profile \* down" "$0"' "$STUB_DOCKER_LOG"
driver_run STUB_FAIL_DOWN="compose.studio.yml"
check "driver: a failed studio down aborts too"              bash -c '[ "$RC" != 0 ] && ! grep -q "^sudo apt install" "$STUB_DOCKER_LOG"'
driver_run STUB_FAIL_DOWN="compose.inference.yml" --force
check "driver: --force installs after a failed down"         bash -c '[ "$RC" = 0 ] && grep -q "^sudo apt install -y nvidia-driver-590" "$STUB_DOCKER_LOG"'
check "driver: --force still shows what did not stop"        err_has 'compose.inference.yml: down failed'
driver_run --force STUB_FAIL_DOWN="compose.inference.yml"
check "driver: --force may come before or after the version" bash -c '[ "$RC" = 0 ] && grep -q "^sudo apt install -y nvidia-driver-590" "$STUB_DOCKER_LOG"'

driver_run STUB_GPU_APPS='4242, python3;4343, VLLM::EngineCore'
check "driver: a compute process still on a GPU aborts"      bash -c '[ "$RC" != 0 ] && ! grep -q "^sudo apt install" "$STUB_DOCKER_LOG"'
check "driver: ...and is listed"                             err_has 'GPU compute processes still running: 4242, python3'
driver_run STUB_SMI_FAIL=1
check "driver: nvidia-smi not answering is a warning, not an abort" bash -c '[ "$RC" = 0 ] && grep -q "^sudo apt install" "$STUB_DOCKER_LOG"'
check "driver: ...and says the GPUs were not verified"       out_has 'not verifying that the GPUs are free'

# The loadout is recorded before /stop clears it, so start-all.sh restores it (#406).
ON_4GPU='{"active_profile": "inference-4gpu", "switching": false, "last_switched": 1700000000.25, "last_stopped": 1699999000.5, "running_services": ["vllm-4gpu"], "last_error": null}'
NOTHING='{"active_profile": null, "switching": false, "last_switched": 1700000000.25, "last_stopped": 1699999000.5, "running_services": [], "last_error": null}'
marker_is() { [ "$(cat "$RESUME" 2>/dev/null)" = "$(printf '%s\n%s\n%s' "$1" "$2" 1699999000.5)" ]; }
driver_run STUB_STATUS="$ON_4GPU"
check "driver: records the active loadout"                   marker_is inference-4gpu 1700000000.25
check "driver: its /stop does not count as the operator's"   log_has 'stop query: .keep_resume=true'
check "driver: prints it"                                    out_has 'Active loadout: inference-4gpu'
check "driver: names it again before the reboot"             out_has 'Loadout to be restored: inference-4gpu'
# aborted runs keep the record: the loadout is already stopped on the second try
driver_run STUB_STATUS="$ON_4GPU" STUB_FAIL_DOWN="compose.inference.yml"
check "driver: an abort keeps the record"                    marker_is inference-4gpu 1700000000.25
driver_keep STUB_STATUS="$NOTHING"
check "driver: a re-run with the loadout already stopped keeps it" marker_is inference-4gpu 1700000000.25
check "driver: ...and still names it"                        out_has 'Loadout to be restored: inference-4gpu'
printf 'inference-4gpu\n1600000000.0\n' > "$RESUME"
driver_keep STUB_STATUS="$NOTHING"
check "driver: a record older than a later activation is dropped" test ! -e "$RESUME"
printf 'inference-4gpu\n1700000000.25\n1600000000.0\n' > "$RESUME"
driver_keep STUB_STATUS="$NOTHING"
check "driver: a record older than a later Stop is dropped"  test ! -e "$RESUME"
check "driver: ...and not announced"                         bash -c '! grep -q "Loadout to be restored" "$0"' "$WORK/out"
driver_run STUB_STATUS="$ON_4GPU"
driver_keep STUB_STATUS='{"active_profile": "idle", "switching": false, "last_switched": 1700000500.0, "last_error": null}'
check "driver: 'idle' active: nothing to restore"            test ! -e "$RESUME"
driver_run
check "driver: unreadable state is said, nothing recorded"   bash -c 'grep -q "Cannot read the active loadout" "$0" && [ ! -e "$1" ]' "$WORK/out" "$RESUME"
driver_run STUB_STATUS="$ON_4GPU" LOADOUT_RESUME_FILE="$WORK/no-such-dir/marker"
check "driver: a record that cannot be written gives the command" out_has 'curl -X POST .*/activate/inference-4gpu'
rm -f "$RESUME"
run_in "$REPO" 'no\n' update-system.sh driver 590 STUB_STATUS="$ON_4GPU"
check "driver: cancelled: nothing recorded"                  test ! -e "$RESUME"

run_in "$REPO" 'yes\n' update-system.sh driver 590 --bogus
check "driver: unknown option is rejected before anything runs" bash -c '[ "$RC" != 0 ] && ! grep -q "compose" "$STUB_DOCKER_LOG"'
run_in "$REPO" 'yes\n' update-system.sh driver 570
check "driver: versions below 580 are still refused"         bash -c '[ "$RC" != 0 ] && ! grep -q "compose" "$STUB_DOCKER_LOG"'

# ══ update-system.sh driver latest (#407) ═════════════════════════════════════
echo "update-system.sh driver latest"
apt_line() { echo "$1/noble-updates $2.95.05-0ubuntu1 amd64 [upgradable from: $2.82.07-0ubuntu1]"; }
latest_run() { run_in "$REPO" 'yes\n' update-system.sh driver latest "STUB_APT_LIST=$1"; }
latest_run "Listing...
$(apt_line libnvidia-compute-590 590)
$(apt_line nvidia-driver-580-open 580)
$(apt_line nvidia-driver-590-open 590)"
check "latest: an upgrade is found and installed"            log_has '^sudo apt install -y nvidia-driver-590-open$'
check "latest: exits 0"                                      rc_is 0
check "latest: says which package before asking"             out_has 'will install nvidia-driver-590-open'
latest_run "$(apt_line nvidia-driver-580-server 580)"
check "latest: a -server driver stays a -server driver"      log_has '^sudo apt install -y nvidia-driver-580-server$'
latest_run "$(apt_line nvidia-driver-580 580)"
check "latest: the plain driver"                             log_has '^sudo apt install -y nvidia-driver-580$'
latest_run "$(apt_line libnvidia-compute-590 590)"
check "latest: no driver package listed: says so"            out_has 'Already on latest driver'
check "latest: ...and touches nothing"                       bash -c '[ "$RC" = 0 ] && ! grep -Eq "^sudo|compose .* down" "$STUB_DOCKER_LOG"'
latest_run "$(apt_line nvidia-driver-570 570)"
check "latest: a branch below 580 is still refused"          bash -c '[ "$RC" != 0 ] && ! grep -Eq "^sudo|compose .* down" "$STUB_DOCKER_LOG"'

# ══ update-system.sh driver: open / proprietary kernel modules ════════════════
echo "update-system.sh driver: module flavour"
pci() { # pci <machine> <address> <vendor> <device> <class>: one sysfs PCI function
    local d="$WORK/pci/$1/$2"
    mkdir -p "$d"
    echo "$3" > "$d/vendor"; echo "$4" > "$d/device"; echo "$5" > "$d/class"
}
# RTX 4090 + A5500: both run either flavour. The 0x2c05 entries are not NVIDIA
# GPUs (another vendor; an NVIDIA audio function) and must not count.
pci older 0000:41:00.0 0x10de 0x2684 0x030000
pci older 0000:42:00.0 0x10de 0x2233 0x030200
pci older 0000:43:00.0 0x1002 0x2c05 0x030000
pci older 0000:43:00.1 0x10de 0x2c05 0x040300
# RTX 4090 + RTX 5070 Ti (Blackwell)
pci blackwell 0000:41:00.0 0x10de 0x2684 0x030000
pci blackwell 0000:81:00.0 0x10de 0x2c05 0x030000
OLDER="NVIDIA_PCI_DIR=$WORK/pci/older"
BLACKWELL="NVIDIA_PCI_DIR=$WORK/pci/blackwell"
echo "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  580.95.05  Release Build" > "$WORK/proc-open"
echo "NVRM version: NVIDIA UNIX x86_64 Kernel Module  580.95.05  Tue Sep 23 2025" > "$WORK/proc-closed"
PROC_OPEN="NVIDIA_PROC_VERSION=$WORK/proc-open"
PROC_CLOSED="NVIDIA_PROC_VERSION=$WORK/proc-closed"
HAS_OPEN="STUB_DPKG=ii  nvidia-driver-580-open"
HAS_CLOSED="STUB_DPKG=ii  nvidia-driver-580"
installs() { grep -Eq "^sudo apt install -y $1\$" "$STUB_DOCKER_LOG"; }
# nothing stopped, installed or rebooted
untouched() { ! grep -Eq '^sudo|compose .* down|/stop' "$STUB_DOCKER_LOG"; }
refused() { [ "$RC" != 0 ] && untouched; }

driver_run "$OLDER" "$HAS_OPEN"
check "flavour: an open driver stays open"                   installs nvidia-driver-590-open
# A two-line dpkg-query warning: its continuation looks like a status line to awk.
# Nothing later shows a stray entry, so look at the list itself: the first tier
# grep reads the whole filtered list on stdin.
(
    export PATH="$STUB:$PATH" "${HAS_OPEN?}" \
        "STUB_DPKG_WARN=dpkg-query: warning: parsing file '/var/lib/dpkg/status' near line 5 package 'foo':\n missing 'Description' field"
    log_error() { echo "$*" >&2; }
    grep() {
        if [ "$1 $2" = "-E --" ]; then tee -a "$WORK/filtered" | command grep "$@"; else command grep "$@"; fi
    }
    : > "$WORK/filtered"
    # shellcheck source=../lib/nvidia-driver.sh
    source "$REAL_ROOT/scripts/lib/nvidia-driver.sh"
    nvidia_detect_installed
)
check "flavour: a dpkg-query warning adds nothing to the package list" \
    test "$(LC_ALL=C sort -u "$WORK/filtered")" = nvidia-driver-580-open
check "flavour: says what is installed"                      out_has 'Installed driver flavour: open \(installed: nvidia-driver-580-open\)'
check "flavour: names the package before asking"             out_has 'will install nvidia-driver-590-open,'
check "flavour: no switch warning when keeping it"           bash -c '! grep -q SWITCHING "$0"' "$WORK/out"
driver_run "$OLDER" "$HAS_CLOSED"
check "flavour: a proprietary driver stays proprietary"      installs nvidia-driver-590
# A real host after a switch to open: held metapackage, removed-but-configured
# proprietary packages, an old kernel's proprietary modules still installed.
driver_run "$BLACKWELL" "STUB_DPKG=rc  nvidia-driver-580;rc  nvidia-dkms-580;ii  linux-modules-nvidia-580-7.0.0-43-generic;hi  nvidia-driver-580-open;un  nvidia-driver-590"
check "flavour: rc / un / linux-modules leftovers are ignored" installs nvidia-driver-590-open
driver_run "$OLDER" "STUB_DPKG=ii  nvidia-driver-580-server-open"
check "flavour: -server-open stays -server-open"             installs nvidia-driver-590-server-open
driver_run "$OLDER" "STUB_DPKG=ii  nvidia-headless-no-dkms-580-server-open;ii  nvidia-utils-580-server"
check "flavour: a headless install is detected"              installs nvidia-driver-590-server-open
driver_run "$OLDER" "STUB_DPKG=ii  nvidia-open;ii  nvidia-kernel-open-dkms"
check "flavour: nvidia-open (NVIDIA repo) is open"           installs nvidia-driver-590-open
driver_run "$OLDER" "$PROC_OPEN"
check "flavour: no packages: the loaded open module counts"  installs nvidia-driver-590-open
driver_run "$OLDER" "$PROC_CLOSED"
check "flavour: no packages: the loaded closed module counts" installs nvidia-driver-590
driver_run "$OLDER" "$HAS_OPEN" "$PROC_CLOSED"
check "flavour: packages win over the loaded module"         installs nvidia-driver-590-open
check "flavour: ...and the difference is said"               out_has 'loaded module is proprietary but the installed packages are open'

BOTH="STUB_DPKG=ii  nvidia-driver-580;ii  nvidia-driver-590-open"
driver_run "$OLDER" "$BOTH"
check "flavour: both installed, none loaded: refuses"        refused
check "flavour: ...and asks for an option"                   err_has 'pass --open or --proprietary'
driver_run "$OLDER" "$BOTH" "$PROC_CLOSED"
check "flavour: both installed: the loaded module decides"   installs nvidia-driver-590
driver_run "$OLDER" "$BOTH" --open
check "flavour: both installed: --open decides"              installs nvidia-driver-590-open

# A failed DKMS build on a new kernel: unpacked and half-configured, no module.
driver_run "$OLDER" "STUB_DPKG=iF  nvidia-dkms-580-open;iU  nvidia-driver-580-open"
check "half-installed: a failed DKMS build stays open"       installs nvidia-driver-590-open
check "half-installed: ...and is reported as open"           out_has 'Installed driver flavour: open'
for st in iU iF iH iW it iHR; do
    driver_run "$OLDER" "STUB_DPKG=$st  nvidia-driver-580-open"
    check "dpkg state $st counts as installed"               installs nvidia-driver-590-open
done

OPEN_MODS="ii  linux-modules-nvidia-580-server-open-7.0.0-44-generic;ii  linux-modules-nvidia-580-server-open-generic"
driver_run "$OLDER" "STUB_DPKG=$OPEN_MODS"
check "only open linux-modules: stays open (and -server)"    installs nvidia-driver-590-server-open
run_in "$REPO" 'yes\n' update-system.sh driver latest --proprietary "$OLDER" "STUB_DPKG=$OPEN_MODS"
check "only open linux-modules: the branch is read too"      installs nvidia-driver-580-server
MIXED_MODS="STUB_DPKG=ii  linux-modules-nvidia-580-7.0.0-43-generic;ii  linux-modules-nvidia-580-open-7.0.0-44-generic"
driver_run "$OLDER" "$MIXED_MODS"
check "open and closed linux-modules only: asks for a flag"  refused
check "open and closed linux-modules only: ...says so"       err_has 'pass --open or --proprietary'
driver_run "$OLDER" "$MIXED_MODS" "$PROC_CLOSED"
check "linux-modules never override the loaded module"       installs nvidia-driver-590

# GTX 1080 (Pascal): the open modules do not support it.
pci pascal 0000:41:00.0 0x10de 0x1b80 0x030000
PASCAL="NVIDIA_PCI_DIR=$WORK/pci/pascal"
driver_run "$PASCAL" "$HAS_CLOSED" --open
check "--open on a pre-Turing GPU: warns, names it"          out_has '0000:41:00.0 \[10de:1b80\]'
check "--open on a pre-Turing GPU: says why"                 out_has 'support Turing and newer only'
driver_run "$PASCAL" "$HAS_CLOSED"
check "pre-Turing kept proprietary: no such warning"         bash -c '! grep -q "Turing" "$0"' "$WORK/out"
driver_run "$OLDER" "$HAS_CLOSED" --open
check "--open on Turing or newer: no such warning"           bash -c '! grep -q "Turing" "$0"' "$WORK/out"

driver_run "$OLDER" "$HAS_CLOSED" --open
check "--open: switches a proprietary driver"                installs nvidia-driver-590-open
check "--open: warns about the switch"                       out_has 'SWITCHING kernel modules from proprietary to open'
driver_run "$OLDER" "$HAS_OPEN" --proprietary
check "--proprietary: switches on older GPUs"                installs nvidia-driver-590
check "--proprietary: warns about the switch"                out_has 'SWITCHING kernel modules from open to proprietary'
driver_run "$OLDER" "$HAS_OPEN" --open --proprietary
check "--open with --proprietary is rejected"                refused

driver_run "$BLACKWELL" "$HAS_OPEN" --proprietary
check "blackwell: --proprietary is refused before anything"  refused
check "blackwell: ...names the GPU"                          err_has '0000:81:00.0 \[10de:2c05\]'
check "blackwell: ...and not the 4090"                       bash -c '! grep -q "10de:2684" "$0"' "$WORK/err"
driver_run "$BLACKWELL" "$HAS_OPEN" --proprietary --force
check "blackwell: --force does not override the refusal"     refused
driver_run "$BLACKWELL" "$HAS_CLOSED"
check "blackwell: a kept proprietary driver is refused too"  refused
check "blackwell: ...pointing at --open"                     err_has 'Re-run with --open'
driver_run "$BLACKWELL" "$HAS_CLOSED" --open
check "blackwell: --open fixes it"                           installs nvidia-driver-590-open
driver_run "$BLACKWELL"
check "blackwell: nothing installed: chooses open"           installs nvidia-driver-590-open
driver_run "$OLDER"
check "older GPUs, nothing installed: proprietary as before" installs nvidia-driver-590
check "older GPUs: no missing-GPU warning"                   bash -c '! grep -q "NO NVIDIA GPU FOUND" "$0"' "$WORK/out"
driver_run "$HAS_CLOSED"
check "no GPU visible: proprietary is installed"             installs nvidia-driver-590
check "no GPU visible: ...with a loud warning"               out_has 'NO NVIDIA GPU FOUND'

run_in "$REPO" '' update-system.sh driver 590 --dry-run "$BLACKWELL" "$HAS_OPEN"
check "dry run: exits 0"                                     rc_is 0
check "dry run: shows the exact package"                     out_has 'Package that would be installed: nvidia-driver-590-open$'
check "dry run: does not ask"                                bash -c '! grep -q "Continue?" "$0"' "$WORK/out"
check "dry run: touches nothing"                             untouched
check "dry run: makes no backup"                             bash -c '! grep -q "Creating backup" "$0"' "$WORK/out"
run_in "$REPO" '' update-system.sh driver 590 --dry-run "$BLACKWELL" "$HAS_CLOSED"
check "dry run: shows the refusal too"                       refused

run_in "$REPO" '' update-system.sh driver latest --dry-run "$OLDER" "$HAS_OPEN" "STUB_APT_LIST=$(apt_line nvidia-driver-590 590)"
check "latest: keeps open even if apt lists the plain name"  out_has 'Package that would be installed: nvidia-driver-590-open$'
latest_flavour() { run_in "$REPO" 'yes\n' update-system.sh driver latest "$OLDER" "$@"; }
latest_flavour "$HAS_CLOSED" "STUB_APT_LIST=$(apt_line nvidia-driver-590 590)" --open
check "latest --open: the listed branch, open"               installs nvidia-driver-590-open
latest_flavour "$HAS_CLOSED" --open
check "latest --open, nothing newer: same branch, open"      installs nvidia-driver-580-open
latest_flavour "$HAS_OPEN" --open
check "latest --open on open, nothing newer: nothing to do"  bash -c '[ "$RC" = 0 ] && ! grep -Eq "^sudo" "$STUB_DOCKER_LOG"'
latest_flavour --open
check "latest --open, branch unknown: asks for a version"    err_has 'give it: driver <VERSION> --open'
check "latest --open, branch unknown: touches nothing"       refused
run_in "$REPO" 'yes\n' update-system.sh driver latest "$BLACKWELL" "$HAS_CLOSED"
check "latest, nothing newer, closed on Blackwell: says so"  out_has 'run driver latest --open'

# ══ deploy-phase02.sh / install-nvidia.sh: module flavour ═════════════════════
echo "deploy-phase02.sh / install-nvidia.sh: module flavour"
mkdir -p "$REPO/configs/drivers" "$WORK/lonely/configs/drivers" "$WORK/tmp"
# Copies: no root check (CI may differ), and a nouveau blacklist that already
# exists, so nothing depends on the host's /etc.
# shellcheck disable=SC2016  # the pattern is the script's literal text
sed 's#\[\[ \$EUID -ne 0 \]\]#true#' "$REAL_ROOT/scripts/deploy-phase02.sh" > "$REPO/scripts/deploy-phase02.sh"
: > "$WORK/blacklist-nouveau.conf"
sed "s#/etc/modprobe.d/blacklist-nouveau.conf#$WORK/blacklist-nouveau.conf#" \
    "$REAL_ROOT/configs/drivers/install-nvidia.sh" > "$REPO/configs/drivers/install-nvidia.sh"
cp "$REPO/configs/drivers/install-nvidia.sh" "$WORK/lonely/configs/drivers/"

DSTUB="$WORK/drv-bin"
mkdir -p "$DSTUB"
# Unlike the one above, exits 1 when a pattern matches nothing, as the real
# dpkg-query does: a `set -e` caller must survive that. Prints the name only when
# the format asks for it.
cat > "$DSTUB/dpkg-query" <<'DPKGEOF'
#!/usr/bin/env bash
pats=() names=0 rc=0
for a in "$@"; do
    case "$a" in *'{Package}'*) names=1 ;; esac
    case "$a" in -*) ;; *) pats+=("$a") ;; esac
done
list=$(printf '%s\n' "${STUB_DPKG:-}" | tr ';' '\n')
for p in "${pats[@]}"; do
    found=0
    while read -r st name; do
        # shellcheck disable=SC2053  # $p is a glob, as for dpkg-query
        [[ -n "$name" && "$name" == $p ]] || continue
        found=1
        if [ "$names" = 1 ]; then printf '%s  %s\n' "$st" "$name"; else printf '%s ' "$st"; fi
    done <<< "$list"
    [ "$found" = 1 ] || rc=1
done
exit $rc
DPKGEOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$DSTUB/dpkg"
printf '#!/usr/bin/env bash\nexit 0\n' > "$DSTUB/wget"
# The stub wget writes nothing; the download checks have test-deploy-partial-installs.sh.
printf '#!/usr/bin/env bash\nexit 0\n' > "$DSTUB/dpkg-deb"
printf '#!/usr/bin/env bash\necho v22.0.0\n' > "$DSTUB/node"
printf '#!/usr/bin/env bash\necho 10.0.0\n' > "$DSTUB/npm"
printf '#!/usr/bin/env bash\necho adapress\n' > "$DSTUB/hostname"
chmod +x "$DSTUB"/*
DPATH="PATH=$DSTUB:$STUB:$PATH"

phase02() { run_in "$REPO" '' deploy-phase02.sh "$DPATH" "$@"; }
nvinstall() { run_in "$REPO" 'n\n' ../configs/drivers/install-nvidia.sh "$DPATH" TMPDIR="$WORK/tmp" "$@"; }
p2_installs() { grep -Eq "^sudo apt-get install -y -q $1 $2\$" "$STUB_DOCKER_LOG"; }
nv_installs() { grep -Eq "^sudo apt-get install -y $1 $2\$" "$STUB_DOCKER_LOG"; }
no_driver_install() { ! grep -Eq '^sudo apt(-get)? install .*nvidia' "$STUB_DOCKER_LOG"; }
# refused: non-zero, and no sudo call beyond the access probe
host_unchanged() { [ "$RC" != 0 ] && ! grep -qv '^sudo -n true$' < <(grep '^sudo' "$STUB_DOCKER_LOG"); }

for script in phase02 nvinstall; do
    if [ "$script" = phase02 ]; then installs_pkg=p2_installs; else installs_pkg=nv_installs; fi

    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-driver-580-open"
    check "$script: an open driver stays open"                 "$installs_pkg" nvidia-driver-595-open nvidia-utils-595
    check "$script: ...and says what is installed"             out_has 'Installed driver flavour: open \(installed: nvidia-driver-580-open\)'
    check "$script: exits 0"                                   rc_is 0
    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-driver-580"
    check "$script: a proprietary driver stays proprietary"    "$installs_pkg" nvidia-driver-595 nvidia-utils-595
    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-headless-no-dkms-580-server-open"
    check "$script: -server-open keeps both (utils: -server)"  "$installs_pkg" nvidia-driver-595-server-open nvidia-utils-595-server
    "$script" "$OLDER" "STUB_DPKG=ii  linux-modules-nvidia-580-open-generic"
    check "$script: only open linux-modules: stays open"       "$installs_pkg" nvidia-driver-595-open nvidia-utils-595
    "$script" "$OLDER" "$PROC_OPEN"
    check "$script: no packages: the loaded open module counts" "$installs_pkg" nvidia-driver-595-open nvidia-utils-595
    "$script" "$OLDER"
    check "$script: fresh host: proprietary"                   "$installs_pkg" nvidia-driver-595 nvidia-utils-595
    check "$script: fresh host: exits 0 (nothing matches dpkg-query)" rc_is 0
    "$script" "$BLACKWELL"
    check "$script: fresh Blackwell host: open"                "$installs_pkg" nvidia-driver-595-open nvidia-utils-595
    "$script" "$BLACKWELL" "STUB_DPKG=ii  nvidia-driver-580-open" DRIVER_VERSION=610
    check "$script: DRIVER_VERSION keeps the flavour"          "$installs_pkg" nvidia-driver-610-open nvidia-utils-610

    "$script" "$BLACKWELL" "STUB_DPKG=ii  nvidia-driver-580"
    check "$script: proprietary on Blackwell is refused, host unchanged" host_unchanged
    check "$script: ...says how to get the open driver"        err_has 'Re-run with DRIVER_FLAVOUR=open'
    "$script" "$BLACKWELL" DRIVER_FLAVOUR=proprietary
    check "$script: asking for proprietary on Blackwell is refused too" host_unchanged
    "$script" "$BLACKWELL" "STUB_DPKG=ii  nvidia-driver-580" DRIVER_FLAVOUR=open
    check "$script: DRIVER_FLAVOUR=open switches"              "$installs_pkg" nvidia-driver-595-open nvidia-utils-595
    check "$script: ...with a warning"                         out_has 'SWITCHING kernel modules from proprietary to open'
    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-driver-580;ii  nvidia-driver-590-open"
    check "$script: both flavours installed: refused, host unchanged" host_unchanged
    check "$script: ...asks for DRIVER_FLAVOUR"                err_has 'pass DRIVER_FLAVOUR=open or DRIVER_FLAVOUR=proprietary'
    "$script" "$OLDER" DRIVER_FLAVOUR=Open
    check "$script: a bad DRIVER_FLAVOUR is refused"           host_unchanged
    check "$script: ...and named"                              err_has "DRIVER_FLAVOUR must be open or proprietary \(got 'Open'\)"
    "$script" "$OLDER" DRIVER_VERSION=595-open
    check "$script: a suffixed DRIVER_VERSION is still refused" host_unchanged
done

nvinstall "$OLDER" "STUB_DPKG=ii  nvidia-driver-595-open"
check "nvinstall: the open driver already there: nothing installed" bash -c '[ "$RC" = 0 ] && ! grep -Eq "^sudo apt(-get)? install" "$STUB_DOCKER_LOG"'
check "nvinstall: ...and says so"                             out_has 'nvidia-driver-595-open already installed'
nvinstall "$OLDER" "STUB_DPKG=hi  nvidia-driver-595"
check "nvinstall: a held, installed driver is skipped"        no_driver_install
nvinstall "$OLDER" "STUB_DPKG=rc  nvidia-driver-595;ii  nvidia-driver-595-open" DRIVER_FLAVOUR=proprietary
check "nvinstall: a removed (rc) package is not 'installed'"  nv_installs nvidia-driver-595 nvidia-utils-595
nvinstall "$OLDER" "STUB_DPKG=iF  nvidia-driver-595-open"
check "nvinstall: a half-configured driver is installed again" nv_installs nvidia-driver-595-open nvidia-utils-595
run_in "$REPO" 'n\n' ../../lonely/configs/drivers/install-nvidia.sh "$DPATH" "$OLDER"
check "nvinstall: without scripts/lib: stops, host unchanged" host_unchanged
check "nvinstall: ...and says why"                            err_has 'run this script from a checkout'

# A newer installed branch is kept unless DRIVER_VERSION is set.
for script in phase02 nvinstall; do
    if [ "$script" = phase02 ]; then installs_pkg=p2_installs; else installs_pkg=nv_installs; fi

    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-driver-610-server-open"
    check "$script: newer branch: says it is kept"             out_has 'Keeping the installed driver branch 610, newer than the default 595'
    if [ "$script" = phase02 ]; then
        check "$script: newer branch: not downgraded"          p2_installs nvidia-driver-610-server-open nvidia-utils-610-server
    else
        check "$script: newer branch: nothing to install"      out_has 'nvidia-driver-610-server-open already installed'
        check "$script: newer branch: no driver install"       no_driver_install
    fi
    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-driver-610-open" DRIVER_VERSION=595
    check "$script: explicit DRIVER_VERSION downgrades"        "$installs_pkg" nvidia-driver-595-open nvidia-utils-595
    check "$script: ...without the keep message"               not out_has 'Keeping the installed driver branch'
    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-driver-610-open" DRIVER_VERSION=
    check "$script: an empty DRIVER_VERSION is the default"    out_has 'Keeping the installed driver branch 610'
    "$script" "$OLDER" "STUB_DPKG=ii  nvidia-open 610.43.02-1ubuntu1"
    check "$script: nvidia-open: branch from its version"      "$installs_pkg" nvidia-driver-610-open nvidia-utils-610
    echo "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  610.43.02  Release Build" > "$WORK/proc-new"
    "$script" "$OLDER" "NVIDIA_PROC_VERSION=$WORK/proc-new"
    check "$script: no packages: the loaded module's branch"   "$installs_pkg" nvidia-driver-610-open nvidia-utils-610
done

# Run through a symlink from outside the checkout.
mkdir -p "$WORK/links"
ln -sf "$REPO/scripts/deploy-phase02.sh" "$WORK/links/deploy-phase02.sh"
ln -sf "$REPO/scripts/update-system.sh" "$WORK/links/update-system.sh"
phase02_link() { run_in "$REPO" '' "../../links/deploy-phase02.sh" "$DPATH" "$OLDER"; }
phase02_link
check "phase02: works through a symlink"                       p2_installs nvidia-driver-595 nvidia-utils-595
run_in "$REPO" '' ../../links/update-system.sh driver 595 --dry-run "$OLDER"
check "update-system: works through a symlink"                 out_has 'Package that would be installed: nvidia-driver-595$'

# dpkg-query failures: only exit 1 (nothing matched) means "not installed".
QSTUB="$WORK/dpkg-fail-bin"
mkdir -p "$QSTUB"
cat > "$QSTUB/dpkg-query" <<'DPKGEOF'
#!/usr/bin/env bash
echo "dpkg-query: stub failure $STUB_DPKG_RC" >&2
exit "$STUB_DPKG_RC"
DPKGEOF
chmod +x "$QSTUB/dpkg-query"
QPATH="PATH=$QSTUB:$DSTUB:$STUB:$PATH"
for script in phase02 nvinstall update; do
    for code in 1 2 127; do
        case "$script" in
            phase02) phase02 "$QPATH" "$OLDER" STUB_DPKG_RC=$code ;;
            nvinstall) nvinstall "$QPATH" "$OLDER" STUB_DPKG_RC=$code ;;
            update) driver_run "$QPATH" "$OLDER" STUB_DPKG_RC=$code ;;
        esac
        if [ "$code" = 1 ]; then
            check "$script: dpkg-query exit 1 is 'nothing installed'" out_has 'No installed NVIDIA driver found'
            check "$script: ...and goes on"                    rc_is 0
        else
            check "$script: dpkg-query exit $code aborts"      rc_nonzero
            check "$script: ...saying why"                     err_has "dpkg-query failed \(exit $code\)"
            check "$script: ...with its message"               err_has "stub failure $code"
            check "$script: ...changing nothing"               not grep -Eq '^sudo (apt|reboot|tee|dpkg)|compose .* down|/stop' "$STUB_DOCKER_LOG"
        fi
    done
done

# ══ MinIO password stays out of argv (#407) ═══════════════════════════════════
echo "setup-minio-buckets.sh / sync-checkpoints.sh"
# A docker that runs the in-container commands for real, and an mc that records its
# arguments and, for `alias set`, what it got on stdin.
MSTUB="$WORK/minio-bin"
mkdir -p "$MSTUB"
cat > "$MSTUB/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_DOCKER_LOG"
case "$1" in
  inspect) echo true ;;
  exec)
    shift
    while [ "$1" = -e ]; do shift 2; done
    shift   # the container
    exec "$@" ;;
esac
EOF
cat > "$MSTUB/mc" <<'EOF'
#!/usr/bin/env python3
# mc as far as these scripts use it. The lifecycle rules of local/outputs are
# $WORK/rules.json; answers and errors are shaped like the pinned mc release's.
# STUB_MC_FAIL="ls add edit rm": those rule commands are refused.
# STUB_MC_LS: print this as the answer of `ilm rule ls`, whatever it is.
# STUB_MC_NO_BUCKET="a b": those buckets are missing and cannot be made.
import json, os, sys

args = sys.argv[1:]
work = os.environ["WORK"]
with open(os.environ["STUB_DOCKER_LOG"], "a") as log:
    log.write("mc " + " ".join(args) + "\n")


def error(code, message):
    cause = {"message": message, "error": {"Code": code}}
    print(json.dumps({"status": "error", "error": {"message": "Unable to do that", "cause": cause}},
                     separators=(",", ":")))
    sys.exit(1)


if args[:2] == ["alias", "set"]:
    with open(work + "/mc.stdin", "w") as f:
        f.write(sys.stdin.read())
elif args[:2] == ["alias", "ls"]:
    sys.exit(1)
elif args[0] in ("ls", "mb"):
    sys.exit(args[-1].rpartition("/")[2] in os.environ.get("STUB_MC_NO_BUCKET", "").split())
elif args[:2] == ["ilm", "rule"]:
    verb, target = args[2], args[-1]
    opts = dict(zip(args[3:-1:2], args[4:-1:2]))
    path = work + "/rules.json"
    rules = []
    if os.path.exists(path):
        with open(path) as f:
            rules = json.load(f)
    if verb in os.environ.get("STUB_MC_FAIL", "").split():
        error("AccessDenied", "Access Denied.")
    if target != "local/outputs":
        error("NoSuchBucket", "unexpected target " + target)
    if verb == "ls":
        if "STUB_MC_LS" in os.environ:
            print(os.environ["STUB_MC_LS"])
            sys.exit(0)
        if not rules:
            error("NoSuchLifecycleConfiguration", "The lifecycle configuration does not exist")
        print(json.dumps({"status": "success", "target": target, "config": {"Rules": rules}},
                         separators=(",", ":")))
        sys.exit(0)
    if verb == "add":
        rules.append({"Expiration": {"Days": int(opts["--expire-days"])},
                      "ID": "nnnnnnnnnnnnnnnnnn%02d" % len(rules), "Status": "Enabled"})
    else:
        found = [r for r in rules if r["ID"] == opts["--id"]]
        if not found:
            error("", "Unable to find rule id")
        if verb == "edit":
            found[0]["Expiration"]["Days"] = int(opts["--expire-days"])
        else:
            rules.remove(found[0])
    with open(path, "w") as f:
        json.dump(rules, f)
EOF
chmod +x "$MSTUB"/*
cp "$REAL_ROOT"/scripts/setup-minio-buckets.sh "$REPO/scripts/"
# /data pointed away: sync-checkpoints.sh checks what it uploaded against the local
# files, and the stub mc below uploads nothing
sed "s|/data/|$WORK/no-data/|g" "$REAL_ROOT/scripts/sync-checkpoints.sh" > "$REPO/scripts/sync-checkpoints.sh"
rm -f "$WORK/rules.json"
PW='p@ss:w0rd/ "q" $x `y` \n %20'
for s in setup-minio-buckets.sh sync-checkpoints.sh; do
    : > "$WORK/mc.stdin"
    # sync-checkpoints.sh takes the value as compose does, so it is quoted there
    if [ "$s" = sync-checkpoints.sh ]; then
        printf "MINIO_ROOT_PASSWORD='%s'\n" "$PW" > "$REPO/docker/.env"
    else
        printf 'MINIO_ROOT_PASSWORD=%s\n' "$PW" > "$REPO/docker/.env"
    fi
    run_in "$REPO" '' "$s" "PATH=$MSTUB:$PATH"
    check "$s: exits 0"                                      rc_is 0
    check "$s: saves the alias backup.sh uses"               log_has '^mc alias set local http://localhost:9000$'
    check "$s: the password is on no command line"           bash -c '! grep -qF -- "$1" "$STUB_DOCKER_LOG"' _ "$PW"
    check "$s: mc gets user and password on stdin, as is"    bash -c '[ "$(cat "$WORK/mc.stdin")" = "admin"$'\''\n'\''"$1" ]' _ "$PW"
done
: > "$REPO/docker/.env"

# ══ outputs expiry: one rule of the script's own, the operator's left alone ════
echo "setup-minio-buckets.sh: outputs expiry"
unset OUTPUTS_EXPIRY_DAYS
echo "MINIO_ROOT_PASSWORD=stub-pw" > "$REPO/docker/.env"
# own <days> <n> [status]: a rule as this script adds it
own() { printf '{"Expiration":{"Days":%d},"ID":"cu0000000000000000%02d","Status":"%s"}' "$1" "$2" "${3:-Enabled}"; }
NEW90='{"Expiration":{"Days":90},"ID":"nnnnnnnnnnnnnnnnnn00","Status":"Enabled"}'
TMP90='{"Expiration":{"Days":90},"ID":"cu000000000000000050","Filter":{"Prefix":"tmp/"},"Status":"Enabled"}'
TAGS7='{"Expiration":{"Days":7},"ID":"cu000000000000000051","Filter":{"And":{"Tags":[{"Key":"k","Value":"v"},{"Key":"a","Value":"b"}]}},"Status":"Enabled"}'
BIG12='{"Expiration":{"Days":12},"ID":"cu000000000000000052","Filter":{"ObjectSizeGreaterThan":1048576},"Status":"Enabled"}'
OLDP='{"Expiration":{"Days":5},"ID":"cu000000000000000053","Prefix":"old/","Status":"Enabled"}'
MORE400='{"Expiration":{"Days":400},"ID":"cu000000000000000054","NoncurrentVersionExpiration":{"NoncurrentDays":5},"Status":"Enabled"}'
NAMED365='{"Expiration":{"Days":365},"ID":"keep-a-year","Status":"Enabled"}'
NAMED20='{"Expiration":{"Days":20},"ID":"short-by-hand","Status":"Enabled"}'
seed() { local IFS=,; echo "[$*]" > "$WORK/rules.json"; }
rules_are() {
    local IFS=,
    python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1])) != json.loads(sys.argv[2]))' \
        "$WORK/rules.json" "[$*]"
}
no_rule_change() { ! grep -Eq '^mc ilm rule (add|edit|rm) ' "$STUB_DOCKER_LOG"; }
expiry() { run_in "$REPO" '' setup-minio-buckets.sh "PATH=$MSTUB:$PATH" "$@"; }

rm -f "$WORK/rules.json"
expiry --check
check "no rule, --check: exit 1"                              rc_is 1
check "...says it is missing"                                out_has 'MISSING +outputs expiry 90 days'
check "...changes nothing"                                   no_rule_change
expiry
check "no rule: one is added"                                rc_is 0
check "...of 90 days"                                        rules_are "$NEW90"
expiry
check "again: exit 0, nothing changed"                       rc_is 0
check "...no rule command but the listing"                   no_rule_change

seed "$(own 90 1)"
expiry OUTPUTS_EXPIRY_DAYS=30 --check
check "another period, --check: exit 1"                      rc_is 1
check "...reports the period found"                          out_has 'DIFFERS +outputs expiry: wanted 30 days, found 90$'
check "...changes nothing"                                   no_rule_change
expiry OUTPUTS_EXPIRY_DAYS=30
check "another period: exit 0"                               rc_is 0
check "...the rule is changed, not doubled"                  rules_are "$(own 30 1)"
check "...by editing it in place"                            bash -c '! grep -Eq "^mc ilm rule (add|rm) " "$0"' "$STUB_DOCKER_LOG"
expiry OUTPUTS_EXPIRY_DAYS=30 --check
check "...and --check is satisfied"                          rc_is 0

seed "$(own 90 1)" "$(own 30 2)"
expiry OUTPUTS_EXPIRY_DAYS=30 --check
check "two rules of its own, --check: exit 1, both periods"  out_has 'found 90 30$'
check "...exit 1"                                            rc_is 1
expiry OUTPUTS_EXPIRY_DAYS=30
check "two rules of its own: the other one is removed"       rules_are "$(own 30 2)"
check "...exit 0"                                            rc_is 0
seed "$(own 30 1)" "$(own 90 2)"
expiry OUTPUTS_EXPIRY_DAYS=45
check "neither has the period: one is edited, one removed"   rules_are "$(own 45 1)"

# A period chosen earlier survives a deploy, which sets no OUTPUTS_EXPIRY_DAYS.
for days in 30 365; do
    seed "$(own "$days" 1)"
    expiry
    check "unset, $days days there: exit 0"                  rc_is 0
    check "...kept, and said so"                             out_has "kept +outputs expiry $days days, not the default 90"
    check "...nothing changed"                               no_rule_change
    expiry --check
    check "...--check: exit 0, reports $days"                bash -c '[ "$RC" = 0 ] && grep -q "expiry '"$days"' days" "$WORK/out"'
done
seed "$(own 90 1)" "$(own 30 2)"
expiry
check "unset, two rules: says the shortest wins"             out_has '2 expiry rules \(days: 90 30\); the shortest wins'
check "...nothing changed"                                   no_rule_change
seed "$NAMED365"
expiry
check "unset, a rule with a name of its own: none added beside it" no_rule_change
seed "$NAMED20" "$(own 90 1)"
expiry
check "unset, a shorter rule of the operator's: says whose it is" out_has 'expiry 20 days, from a rule this script did not add'
check "...nothing changed"                                   no_rule_change
seed "$(own 90 1 Disabled)"
expiry
check "unset, disabled rule: stays off"                      no_rule_change
check "...and says so"                                       out_has 'outputs expiry is off'

# The operator's rules stay as they are, whatever is asked for.
OTHERS=("$TMP90" "$TAGS7" "$BIG12" "$OLDP" "$MORE400" "$NAMED365" "$(own 15 9 Disabled)")
seed "${OTHERS[@]}" "$(own 90 1)"
expiry OUTPUTS_EXPIRY_DAYS=30
check "operator's rules beside its own: exit 0"              rc_is 0
check "...only its own is changed"                           rules_are "${OTHERS[@]}" "$(own 30 1)"
check "...every rule command is for outputs"                 bash -c '! grep "^mc ilm" "$0" | grep -qv " local/outputs$"' "$STUB_DOCKER_LOG"
seed "$TMP90" "$TAGS7" "$OLDP"
expiry
check "rules for a prefix or tags are not the expiry of outputs" rules_are "$TMP90" "$TAGS7" "$OLDP" \
    '{"Expiration":{"Days":90},"ID":"nnnnnnnnnnnnnnnnnn03","Status":"Enabled"}'
seed "$NAMED20"
expiry OUTPUTS_EXPIRY_DAYS=90
check "a shorter rule of the operator's: its own is added"   rules_are "$NAMED20" \
    '{"Expiration":{"Days":90},"ID":"nnnnnnnnnnnnnnnnnn01","Status":"Enabled"}'
check "...and the shorter one is pointed out"                out_has 'another rule, not added by this script, expires outputs after 20 days'
seed "$NAMED365"
expiry OUTPUTS_EXPIRY_DAYS=365
check "the operator already has the period asked: nothing added" no_rule_change
check "...exit 0"                                            rc_is 0

# A failure part way never leaves outputs without its rules.
seed "$(own 90 1)" "$(own 60 2)"
expiry OUTPUTS_EXPIRY_DAYS=30 STUB_MC_FAIL=edit
check "edit refused: exit 1"                                 rc_is 1
check "...says so"                                           err_has 'FAILED +changing outputs expiry from 90 to 30 days'
check "...both rules are still there"                        rules_are "$(own 90 1)" "$(own 60 2)"
expiry OUTPUTS_EXPIRY_DAYS=30 STUB_MC_FAIL=rm
check "removal refused: exit 1"                              rc_is 1
check "...says which rule is left"                           err_has 'FAILED +removing the old 60-day rule'
check "...the new period is in place"                        rules_are "$(own 30 1)" "$(own 60 2)"
rm -f "$WORK/rules.json"
expiry STUB_MC_FAIL=add
check "add refused: exit 1"                                  rc_is 1
check "...says so"                                           err_has 'FAILED +outputs expiry rule'
seed "$(own 30 1)"
for asked in "" 90; do
    expiry OUTPUTS_EXPIRY_DAYS=$asked STUB_MC_FAIL=ls
    check "rules unreadable (asked '$asked'): exit 1"        rc_is 1
    check "...with mc's reason"                              err_has 'cannot read the lifecycle rules of outputs: Access Denied'
    check "...nothing changed"                               no_rule_change
done

# Whole-bucket expiry in other forms: there already, and not the script's.
DATED='{"Expiration":{"Date":"2099-01-01T00:00:00Z"},"ID":"cu000000000000000060","Status":"Enabled"}'
ALLV='{"Expiration":{"Days":90,"ExpiredObjectAllVersions":true},"ID":"cu000000000000000061","Status":"Enabled"}'
MARKER='{"Expiration":{"Days":90,"ExpiredObjectDeleteMarker":true},"ID":"cu000000000000000062","Status":"Enabled"}'
ALLV300='{"AllVersionsExpiration":{"Days":300},"ID":"cu000000000000000063","Status":"Enabled"}'
NOEXPIRY='{"ID":"cu000000000000000064","NoncurrentVersionExpiration":{"NoncurrentDays":5},"Status":"Enabled"}'
MARKERS='{"Expiration":{"ExpiredObjectDeleteMarker":true},"DelMarkerExpiration":{"Days":3},"ID":"cu000000000000000065","Status":"Enabled"}'
DATEPRE='{"Expiration":{"Date":"2099-01-01T00:00:00Z"},"ID":"cu000000000000000066","Filter":{"Prefix":"tmp/"},"Status":"Enabled"}'

seed "$DATED"
expiry
check "a rule by date, unset: exit 0"                        rc_is 0
check "...no rule in days is added beside it"                no_rule_change
check "...says what was found"                               out_has 'expires everything in outputs from 2099-01-01'
check "...and that none was added"                           out_has 'no 90-day rule added'
expiry --check
check "...--check: exit 0, says the date"                    bash -c '[ "$RC" = 0 ] && grep -q "from 2099-01-01" "$WORK/out"'
expiry OUTPUTS_EXPIRY_DAYS=30 --check
check "a rule by date, variable set, --check: exit 1"        rc_is 1
check "...the days are missing"                              out_has 'MISSING +outputs expiry 30 days'
check "...and the date is said"                              out_has 'from 2099-01-01'
check "...changes nothing"                                   no_rule_change
expiry OUTPUTS_EXPIRY_DAYS=30
check "a rule by date, variable set: its own is added"       rules_are "$DATED" \
    '{"Expiration":{"Days":30},"ID":"nnnnnnnnnnnnnnnnnn01","Status":"Enabled"}'
expiry OUTPUTS_EXPIRY_DAYS=45
check "...and changed later, the date rule left"             rules_are "$DATED" \
    '{"Expiration":{"Days":45},"ID":"nnnnnnnnnnnnnnnnnn01","Status":"Enabled"}'
seed "$DATED" "$(own 90 1)"
expiry
check "a rule by date beside its own, unset: both said"      bash -c 'grep -q "from 2099-01-01" "$WORK/out" && grep -q "ok  *outputs expiry 90 days" "$WORK/out"'
check "...nothing changed"                                   no_rule_change

for form in "$ALLV" "$MARKER"; do
    seed "$form" "$(own 60 1)"
    expiry OUTPUTS_EXPIRY_DAYS=30
    check "days with another action is not its own: left"    rules_are "$form" "$(own 30 1)"
done
seed "$ALLV300"
expiry
check "expiry of all versions counts: none added"            no_rule_change
check "...with its period"                                   out_has 'expiry 300 days, from a rule this script did not add'
seed "$NOEXPIRY" "$MARKERS" "$DATEPRE"
expiry
check "old versions, markers, a prefix by date: not the expiry of outputs" rules_are \
    "$NOEXPIRY" "$MARKERS" "$DATEPRE" '{"Expiration":{"Days":90},"ID":"nnnnnnnnnnnnnnnnnn03","Status":"Enabled"}'

# --check writes nothing when the variable is set and there is no rule of its own.
for state in none "$NAMED365"; do
    rm -f "$WORK/rules.json"
    [ "$state" = none ] || seed "$state"
    expiry OUTPUTS_EXPIRY_DAYS=30 --check
    check "variable set, no rule of its own, --check: exit 1" rc_is 1
    check "...says it is missing"                            out_has 'MISSING +outputs expiry 30 days'
    check "...changes nothing"                               no_rule_change
done

# An answer the script cannot read is not "no rules".
seed "$(own 30 1)"
for answer in '' 'not json' '{}' '{"status":"success"}' '{"status":"success","config":{"Rules":null}}' \
    '{"status":"success","config":{"Rules":[{"Expiration":{"Date":5},"ID":"x","Status":"Enabled"}]}}'; do
    for asked in "" 90; do
        expiry OUTPUTS_EXPIRY_DAYS=$asked "STUB_MC_LS=$answer"
        check "answer '$answer' (asked '$asked'): exit 1"    rc_is 1
        check "...says it cannot read the rules"             err_has 'cannot read the lifecycle rules of outputs: unexpected answer from mc'
        check "...nothing changed"                           no_rule_change
    done
done

# After a failed bucket step the expiry is looked at only if outputs is there.
rm -f "$WORK/rules.json"
for mode in --check ""; do
    expiry $mode STUB_MC_NO_BUCKET=outputs
    check "no outputs bucket ($mode): exit 1"                rc_is 1
    check "...no lifecycle command at all"                   bash -c '! grep -q "^mc ilm" "$0"' "$STUB_DOCKER_LOG"
    check "...and no word about the expiry"                  bash -c '! grep -q "expiry" "$WORK/out" "$WORK/err"'
done
expiry STUB_MC_NO_BUCKET=models
check "another bucket fails: exit 1"                         rc_is 1
check "...the expiry on outputs is still set"                rules_are "$NEW90"

for bad in 0 -1 030 1.5 30d ' ' 100000; do
    expiry "OUTPUTS_EXPIRY_DAYS=$bad"
    check "OUTPUTS_EXPIRY_DAYS='$bad': exit 2"               rc_is 2
    check "...before docker is asked anything"               test ! -s "$STUB_DOCKER_LOG"
done
rm -f "$WORK/rules.json"
: > "$REPO/docker/.env"

# ══ storage setup: owner and modes (#407) ═════════════════════════════════════
# The commands only: what they leave behind is in test-storage-owner.sh.
echo "setup-storage*.sh"
# `id` is stubbed so the result does not depend on who runs the tests.
ISTUB="$WORK/id-bin"
mkdir -p "$ISTUB" "$WORK/data/models" "$WORK/data/outputs"
printf '#!/usr/bin/env bash\ncase "$1" in -u) echo "${STUB_UID:-4242}" ;; -g) echo "${STUB_GID:-4343}" ;; esac\n' > "$ISTUB/id"
chmod +x "$ISTUB/id"
for s in setup-storage.sh setup-storage-phase04.sh setup-storage-phase07.sh; do
    sed "s#/data\([/ \"']\|\$\)#$WORK/data\1#g" "$REAL_ROOT/scripts/$s" > "$REPO/scripts/$s"
done
cp "$REAL_ROOT/scripts/mark-data-disk.sh" "$REPO/scripts/"   # setup-storage.sh calls it
for s in setup-storage.sh setup-storage-phase04.sh setup-storage-phase07.sh; do
    run_in "$REPO" '' "$s" "PATH=$ISTUB:$STUB:$PATH" SUDO_UID= SUDO_GID=
    check "$s: exits 0"                                      rc_is 0
    check "$s: chowns to the invoking user"                  log_has '^sudo find .* -uid 0 -execdir chown -h 4242:4343 '
    check "$s: no recursive chown"                           bash -c '! grep -Eq "chown -R" "$STUB_DOCKER_LOG"'
    run_in "$REPO" '' "$s" "PATH=$ISTUB:$STUB:$PATH" STUB_UID=0 STUB_GID=0 SUDO_UID=1234 SUDO_GID=1235
    check "$s: under sudo, chowns to the user behind it, not root" log_has ' -execdir chown -h 1234:1235 '
    run_in "$REPO" '' "$s" "PATH=$ISTUB:$STUB:$PATH" STUB_UID=0 STUB_GID=0 SUDO_UID= SUDO_GID=
    check "$s: as plain root, ownership is left alone"       bash -c '[ "$RC" = 0 ] && ! grep -E "^sudo (find .*-exec )?chown" "$STUB_DOCKER_LOG" | grep -qv " 1000:1000 .*/data/n8n "'
done
run_in "$REPO" '' setup-storage-phase07.sh "PATH=$ISTUB:$STUB:$PATH" SUDO_UID= SUDO_GID=
check "phase07 storage: n8n belongs to uid 1000 only"        bash -c 'grep "chown.*/n8n" "$STUB_DOCKER_LOG" | grep -v "^sudo find " | grep -qv "^sudo chown -h 1000:1000 "; [ $? = 1 ]'
check "phase07 storage: n8n does belong to uid 1000"         log_has "^sudo chown -h 1000:1000 $WORK/data/n8n $WORK/data/n8n-files\$"
check "phase07 storage: the user gets every other folder"    log_has "^sudo find $WORK/data/datasets .* $WORK/data/audio -maxdepth 0 -type d -uid 0 -execdir chown -h 4242:4343 "
check "phase07 storage: exits 0"                             rc_is 0
check "phase07 storage: no recursive chmod"                  bash -c '! grep -q "^sudo chmod -R" "$STUB_DOCKER_LOG"'
check "phase07 storage: the top directories are still 755"   log_has "^sudo chmod 755 .*$WORK/data/models( |\$)"
check "deploy-phase09: no recursive chmod of documents"      bash -c '! grep -q "chmod -R" "$1"' _ "$REAL_ROOT/scripts/deploy-phase09.sh"

# ══ update-system.sh images (#169) ════════════════════════════════════════════
echo "update-system.sh images"
NOSTATE="LOADOUT_STATE_FILE=$WORK/no-such-state.json"
STATUS_4GPU='{"active_profile": "4gpu", "switching": false, "running_services": ["vllm-4gpu", "vllm-embed"]}'
pulled() { log_has "compose -f $REPO/docker/$1 pull --ignore-buildable $2( |\$)"; }
run_in "$WORK/elsewhere" '' update-system.sh images $NOSTATE STUB_STATUS="$STATUS_4GPU"
check "images: exits 0 from another cwd"                     rc_is 0
check "images: names the active loadout"                     out_has 'Active loadout: 4gpu \(from api\)'
check "images: pulls the active vllm-4gpu and vllm-embed by name" pulled compose.inference.yml 'vllm-4gpu vllm-embed'
check "images: does not pull other GPU services"             bash -c '! grep -Eq "pull.*(vllm-pair|huihui|kohya|comfyui)" "$0"' "$STUB_DOCKER_LOG"
check "images: pulls the non-GPU label-studio by name"       pulled compose.training.yml 'label-studio'
check "images: pulls rembg from the studio file"             pulled compose.studio.yml 'rembg'
check "images: includes the caddy file"                      log_has "compose -f $REPO/docker/compose.caddy.yml pull"
check "images: pulls openhands from the codegen file"        pulled compose.codegen.yml 'openhands'
# Drift guard: a compose file added to docker/ must land in the "all" list.
for f in $COMPOSE_FILES; do
    check "images: the default run pulls from $f"            log_has "compose -f $REPO/docker/$f pull"
done
check "images: no bare pull (every pull names services)"     bash -c '! grep -Eq "pull( --[a-z-]+)*$" "$0"' "$STUB_DOCKER_LOG"
check "images: paths are absolute (no ./docker)"             bash -c '! grep -q -- "-f \./docker" "$0"' "$STUB_DOCKER_LOG"

run_in "$WORK/elsewhere" '' update-system.sh images $NOSTATE STUB_STATUS='{"active_profile": "kohya", "switching": false, "running_services": ["kohya"]}'
check "images: another loadout pulls its own GPU service"    pulled compose.training.yml 'label-studio kohya'
check "images: ...and not vllm-4gpu"                         bash -c '! grep -q "pull.*vllm-4gpu" "$0"' "$STUB_DOCKER_LOG"

echo '{"active_profile": "4gpu", "switching": false, "running_services": ["vllm-embed"]}' > "$WORK/state.json"
run_in "$WORK/elsewhere" '' update-system.sh images LOADOUT_STATE_FILE="$WORK/state.json" STUB_CURL_FAIL=1
check "images: falls back to the state file"                 pulled compose.inference.yml 'vllm-embed'

run_in "$WORK/elsewhere" '' update-system.sh images $NOSTATE STUB_CURL_FAIL=1
check "images: loadout unreadable still exits 0"             rc_is 0
check "images: loadout unreadable warns and suggests --all-profiles" out_has 'Use --all-profiles'
check "images: loadout unreadable pulls no GPU service"      bash -c '! grep -Eq "pull.*(vllm|kohya|comfyui)" "$0"' "$STUB_DOCKER_LOG"
check "images: loadout unreadable still pulls non-GPU ones"  pulled compose.studio.yml 'rembg'

run_in "$WORK/elsewhere" '' update-system.sh images --all-profiles $NOSTATE STUB_CURL_FAIL=1
check "--all-profiles: exits 0"                              rc_is 0
for f in $COMPOSE_FILES; do
    check "--all-profiles: pulls $f with --profile '*'"      log_has "compose -f $REPO/docker/$f --profile \\* pull --ignore-buildable\$"
done

run_in "$WORK/elsewhere" '' update-system.sh images compose.webui.yml $NOSTATE STUB_STATUS="$STATUS_4GPU"
check "images FILE: pulls only that file"                    bash -c '[ "$(grep -c " pull" "$0")" = 1 ] && grep -q "compose.webui.yml" "$0"' "$STUB_DOCKER_LOG"

run_in "$WORK/elsewhere" '' update-system.sh images $NOSTATE STUB_STATUS="$STATUS_4GPU" STUB_FAIL_PULL="compose.studio.yml"
check "images: a failed pull exits non-zero"                 rc_nonzero
check "images: shows the compose error"                      err_has 'stub: pull failed for compose.studio.yml'
check "images: names the failed file"                        err_has 'Pull failed for: docker/compose.studio.yml'
check "images: the other files are still pulled"             pulled compose.webui.yml '[a-z-]+'

run_in "$WORK/elsewhere" '' update-system.sh images $NOSTATE STUB_STATUS='{"active_profile": "x", "switching": false, "running_services": ["vllm-4gpu", "ghost-svc"]}'
check "images: a loadout service in no compose file is reported" out_has "Loadout service 'ghost-svc' is not defined in any compose file"
check "images: ...and the known one is not"                  bash -c '! grep -q "Loadout service .vllm-4gpu. is not defined" "$WORK/out"'
check "images: ...but the run still pulls the rest and exits 0" bash -c '[ "$RC" = 0 ] && grep -q "pull.*vllm-4gpu" "$STUB_DOCKER_LOG"'
run_in "$WORK/elsewhere" '' update-system.sh images compose.webui.yml $NOSTATE STUB_STATUS='{"active_profile": "x", "switching": false, "running_services": ["vllm-4gpu"]}'
check "images FILE: no 'not defined' warning for a service in another file" bash -c '! grep -q "is not defined in any compose file" "$WORK/out"'

run_in "$WORK/elsewhere" '' update-system.sh images compose.webiu.yml $NOSTATE STUB_STATUS="$STATUS_4GPU"
check "images FILE that does not exist: fails"               rc_nonzero
check "images FILE that does not exist: says so, lists the files" bash -c 'grep -q "No compose file docker/compose.webiu.yml" "$0" && grep -q "^  compose.webui.yml$" "$0"' "$WORK/err"
check "images FILE that does not exist: does not say images were pulled" bash -c '! grep -q "Images pulled" "$WORK/out"'
run_in "$WORK/elsewhere" '' update-system.sh images compose.webiu.yml compose.webui.yml $NOSTATE STUB_STATUS="$STATUS_4GPU"
check "images with two FILEs: refused, nothing pulled"       bash -c '[ "$RC" != 0 ] && ! grep -q " pull" "$0"' "$STUB_DOCKER_LOG"
run_in "$WORK/elsewhere" '' update-system.sh images docker/compose.webui.yml $NOSTATE STUB_STATUS="$STATUS_4GPU"
check "images FILE: the docker/ prefix is accepted"          bash -c '[ "$RC" = 0 ] && grep -q "compose.webui.yml pull" "$0"' "$STUB_DOCKER_LOG"
# Roll back in the UI starts the image an update left without a tag (api/stack.py).
check "images: removes no image"                             bash -c '! grep -Eq "docker (image (prune|rm)|rmi|system prune)" "$0"' "$STUB_DOCKER_LOG"
run_in "$WORK/elsewhere" '' update-system.sh images compose.webui.yml $NOSTATE STUB_STATUS="$STATUS_4GPU" STUB_DANGLING="aaa bbb aaa"
check "images: says how many old ones are kept, and why"     out_has 'kept because Roll back in the UI may need them: 2$'

run_in "$WORK/elsewhere" '' update-system.sh images --bogus
check "images: unknown option is rejected"                   rc_nonzero

# ══ update-system.sh check (#181) ═════════════════════════════════════════════
echo "update-system.sh check"
# With a plain echo a colour variable prints as the text "\033[0;32m".
check "no script prints colour codes as text"                bash -c '! grep -nE "echo +(-n +)?\"[^\"]*[$][{]?(RED|GREEN|GRN|YELLOW|YLW|BLUE|CYAN|BOLD|NC)\\b" "$1"/scripts/*.sh "$1"/configs/drivers/*.sh' _ "$REAL_ROOT"
run_in "$WORK/elsewhere" '' update-system.sh check
check "check: exits 0 when the dry-run pull works"           rc_is 0
check "check: does not report a failure"                     bash -c '! grep -Eqi "check failed|incomplete" "$0" "$1"' "$WORK/out" "$WORK/err"
for f in $COMPOSE_FILES; do
    check "check: dry-runs $f by absolute path, profiles on" log_has "compose -f $REPO/docker/$f --profile \\* pull --dry-run"
done
check "check: the inference file is no longer the only one"  bash -c '[ "$(grep -c "pull --dry-run" "$0")" -gt 1 ]' "$STUB_DOCKER_LOG"
check "check: no stderr redirect hides a compose error"      bash -c '! grep -E "pull --dry-run.*2>/dev/null" "$0"' "$REPO/scripts/update-system.sh"

# The driver line: "up to date" only with a working apt and a list from this week.
if grep -q '^ID=ubuntu$' /etc/os-release 2>/dev/null; then
    A="$WORK/apt-state"; mkdir -p "$A/periodic" "$A/lists"
    chk() { run_in "$WORK/elsewhere" '' update-system.sh check APT_STATE_DIR="$A" "$@"; }
    not_current() { ! grep -q 'Up to date' "$WORK/out"; }
    touch "$A/periodic/update-success-stamp"
    chk
    check "check driver: fresh list, nothing newer: up to date" out_has "Status: .*Up to date.* .apt's list is 0 days old"
    chk STUB_APT_LIST='nvidia-driver-595-open/noble 595.1 amd64 [upgradable from: 590.1]'
    check "check driver: a newer one is shown"               out_has 'Available: nvidia-driver-595-open'
    chk STUB_APT_FAIL=1
    check "check driver: apt fails: exits non-zero"          rc_nonzero
    check "check driver: apt fails: shows apt's message"     err_has 'E: stub apt error'
    check "check driver: apt fails: not called up to date"   not_current
    touch -d '30 days ago' "$A/periodic/update-success-stamp"
    chk
    check "check driver: old list: says how old"             out_has 'that list is 30 days old. Run: sudo apt update'
    check "check driver: old list: not called up to date"    not_current
    rm "$A/periodic/update-success-stamp"; touch -d '9 days ago' "$A/lists"
    chk
    check "check driver: no stamp: the list folder's time"   out_has 'that list is 9 days old'
    chk APT_STATE_DIR="$WORK/none"
    check "check driver: age unknown: says so"               bash -c 'grep -q "its age is unknown" "$0" && ! grep -q "Up to date" "$0"' "$WORK/out"
    chk STUB_SMI_FAIL=1
    check "check driver: nvidia-smi fails: version unknown"  out_has 'Current: .*unknown, nvidia-smi gives an error'
fi
run_in "$REPO" '' update-system.sh driver latest STUB_APT_FAIL=1 STUB_DPKG='ii nvidia-driver-590'
check "driver latest, apt fails: stops"                      rc_nonzero
check "driver latest, apt fails: not called the latest"      bash -c '! grep -q "Already on latest" "$0" && grep -q "Cannot tell the latest driver" "$1"' "$WORK/out" "$WORK/err"

run_in "$WORK/elsewhere" '' update-system.sh check STUB_FAIL_PULL="compose.inference.yml"
check "check: a failing pull exits non-zero"                 rc_nonzero
check "check: shows the compose error"                       err_has 'stub: pull failed for compose.inference.yml'
check "check: says the image check failed"                   err_has 'Image update check failed for docker/compose.inference.yml'
check "check: the other stacks were still checked"           log_has "compose -f $REPO/docker/compose.voice.yml --profile \\* pull --dry-run"
check "check: only the failing stack is reported"            bash -c '[ "$(grep -c "Image update check failed" "$0")" = 1 ]' "$WORK/err"
check "check: says the check is incomplete"                  err_has 'Update check incomplete'
check "check: no longer calls a hard failure a network blip" bash -c '! grep -q "requires network" "$0" "$1"' "$WORK/out" "$WORK/err"
check "check: the other sections still ran"                  out_has 'Python Packages'

# ══ remove_orphan (#169) ══════════════════════════════════════════════════════
echo "remove_orphan"
orphan() { # orphan <container> <project> [VAR=value]: run remove_orphan in a subshell
    local c=$1 p=$2
    shift 2
    : > "$STUB_DOCKER_LOG"
    RC=0
    env PATH="$STUB:$PATH" "$@" bash -c 'source "$0/scripts/lib/container-helpers.sh"; remove_orphan "$1" "$2"' "$REPO" "$c" "$p" \
        > "$WORK/out" 2> "$WORK/err" || RC=$?
}
orphan vllm-4gpu ai-inference STUB_ORPHANS="vllm-4gpu:other-project:true"
check "running orphan: refused (non-zero)"                   rc_nonzero
check "running orphan: not removed"                          bash -c '! grep -q "docker rm" "$0"' "$STUB_DOCKER_LOG"
check "running orphan: says what it is"                      err_has 'REFUSING to remove running container vllm-4gpu'
check "running orphan: names its project"                    err_has 'compose project: other-project'
check "running orphan: names its image"                      err_has 'image: +stub/image:1'
check "running orphan: tells how to remove it by hand"       err_has 'docker rm -f vllm-4gpu'
orphan vllm-4gpu ai-inference STUB_ORPHANS="vllm-4gpu:other-project:true" REMOVE_ORPHAN_FORCE=1
check "running orphan + REMOVE_ORPHAN_FORCE=1: removed"      log_has 'docker rm -f vllm-4gpu'
orphan vllm-4gpu ai-inference STUB_ORPHANS="vllm-4gpu:other-project:false"
check "stopped orphan: removed as before"                    log_has 'docker rm -f vllm-4gpu'
check "stopped orphan: exits 0"                              rc_is 0
orphan vllm-4gpu ai-inference STUB_ORPHANS="vllm-4gpu:ai-inference:true"
check "running container in the right project: left alone"   bash -c '! grep -q "docker rm" "$0"' "$STUB_DOCKER_LOG"
check "running container in the right project: exits 0"      rc_is 0
orphan vllm-4gpu ai-inference STUB_ORPHANS=""
check "no such container: nothing to do"                     rc_is 0

# A volume that the new container would not use stops it, running or not.
no_rm() { ! grep -q "docker rm" "$STUB_DOCKER_LOG"; }
for running in false true; do
    orphan postgres ai-storage STUB_ORPHANS="postgres:oldproj:$running" STUB_MOUNTS="oldproj_postgres-data"
    check "old project's volume, running=$running: stops"       rc_nonzero
    check "old project's volume, running=$running: not removed" no_rm
    check "old project's volume, running=$running: named"       err_has 'data stays in: oldproj_postgres-data +\(the new one gets: ai-storage_postgres-data\)$'
    check "old project's volume, running=$running: short"      bash -c '[ "$(wc -l < "$0")" -le 12 ]' "$WORK/err"
done
check "volume: names the container and its project"          err_has 'new postgres \(project ai-storage, not oldproj\)'
check "volume: says what to do"                              bash -c 'grep -q "sudo bash scripts/backup.sh" "$0" && grep -q "REMOVE_ORPHAN_NEW_VOLUMES=1" "$0"' "$WORK/err"
check "volume: the run to keep and to restore"               bash -c 'grep -q "Copy that run.s folder out of /data/backups" "$0" && grep -q "into the NEW volume, from the run of step 1" "$0"' "$WORK/err"
check "volume, running: FORCE is needed too"                 err_has 'as it runs, REMOVE_ORPHAN_FORCE=1'
check "volume, running: not told to start it"                bash -c '! grep -q "docker start" "$0"' "$WORK/err"
check "running postgres: what writes to it is stopped"       err_has '1\. docker stop langfuse; sudo bash scripts/backup.sh '
check "running postgres: not stopped itself"                 bash -c '! grep -q "docker stop postgres" "$0"' "$WORK/err"
check "Prometheus: the variable comes after sudo"            err_has 'Prometheus only as: sudo BACKUP_PROMETHEUS=1 bash scripts/backup.sh'
check "both variables count in later phases too"             err_has 'REMOVE_ORPHAN_FORCE=1 \(both count for every container of the run, later phases too\)'
orphan dify-db ai-agentic STUB_ORPHANS="dify-db:oldproj:true" STUB_MOUNTS="oldproj_dify-db-data"
check "running dify-db: what writes to it is stopped"        err_has '1\. docker stop dify-api dify-worker dify-beat dify-plugin-daemon; sudo bash scripts/backup.sh$'
check "running dify-db: FORCE is needed"                     err_has 'as it runs, REMOVE_ORPHAN_FORCE=1'
orphan qdrant ai-storage STUB_ORPHANS="qdrant:oldproj:true" STUB_MOUNTS="oldproj_qdrant-data"
check "running, no database: stopped before the backup"      err_has '1\. docker stop qdrant; sudo bash scripts/backup.sh +\(stopped first'
check "running, no database: stopped by then, no FORCE"      bash -c '! grep -q REMOVE_ORPHAN_FORCE "$0"' "$WORK/err"
orphan qdrant ai-storage STUB_ORPHANS="qdrant:oldproj:false" STUB_MOUNTS="oldproj_qdrant-data"
check "stopped, no database: only the backup"                bash -c 'grep -qx "    1. sudo bash scripts/backup.sh" "$0" && ! grep -q "docker st" "$0"' "$WORK/err"
check "volume, running: no bare docker rm advice"            bash -c '! grep -q "docker rm" "$0"' "$WORK/err"
orphan postgres ai-storage STUB_ORPHANS="postgres:oldproj:false" STUB_MOUNTS="oldproj_postgres-data"
check "stopped database: start it, back up, stop it"         err_has 'docker start postgres .*; sudo bash scripts/backup.sh; docker stop postgres'
check "stopped database: and if it will not start"           err_has 'will not start.*exit 1 are then expected'
orphan qdrant ai-storage STUB_ORPHANS="qdrant::false" STUB_MOUNTS="mydata"
check "made by hand, own volume name: stops"                 rc_nonzero
check "made by hand: project none, volume named"             err_has 'not none\).*'
check "made by hand: the new name only as a pattern"         err_has 'data stays in: mydata +\(the new one gets: ai-storage_<name>\)$'
check "not a database: no docker start"                      bash -c '! grep -q "docker start" "$0"' "$WORK/err"
orphan qdrant ai-storage STUB_ORPHANS="qdrant::false" STUB_MOUNTS="ai-storage_qdrant-data"
check "the volume the new one uses: removed"                 log_has 'docker rm -f qdrant'
check "the volume the new one uses: exits 0"                 rc_is 0
orphan dify-db ai-agentic STUB_ORPHANS="dify-db:ai-agentic-old:false" STUB_MOUNTS="ai-agentic-old_dify-db-data ai-agentic_dify-storage"
check "one of two volumes left behind: only that one named"  err_has 'data stays in: ai-agentic-old_dify-db-data +\(the new one gets: ai-agentic_dify-db-data\)$'
orphan postgres ai-storage STUB_ORPHANS="postgres:oldproj:true" STUB_MOUNTS="oldproj_postgres-data" REMOVE_ORPHAN_FORCE=1
check "REMOVE_ORPHAN_FORCE=1 alone: volumes still stop it"   no_rm
orphan postgres ai-storage STUB_ORPHANS="postgres:oldproj:true" STUB_MOUNTS="oldproj_postgres-data" REMOVE_ORPHAN_NEW_VOLUMES=1
check "NEW_VOLUMES=1 alone, running: still refused"          bash -c '! grep -q "docker rm" "$0" && grep -q "REFUSING to remove running" "$1"' "$STUB_DOCKER_LOG" "$WORK/err"
orphan postgres ai-storage STUB_ORPHANS="postgres:oldproj:false" STUB_MOUNTS="oldproj_postgres-data" REMOVE_ORPHAN_NEW_VOLUMES=1
check "NEW_VOLUMES=1, stopped: removed"                      log_has 'docker rm -f postgres'
check "NEW_VOLUMES=1: says the volume is kept"               out_has 'Kept, not used by the new one: oldproj_postgres-data'
check "NEW_VOLUMES=1: says it still has to be restored"      out_has 'restore it into the new volume from a backup made before'
orphan postgres ai-storage STUB_ORPHANS="postgres:oldproj:true" STUB_MOUNTS="oldproj_postgres-data" REMOVE_ORPHAN_NEW_VOLUMES=1 REMOVE_ORPHAN_FORCE=1
check "both variables, running: removed"                     log_has 'docker rm -f postgres'
anon=$(printf 'a%.0s' {1..64})
orphan searxng ai-webui STUB_ORPHANS="searxng:oldproj:false" STUB_MOUNTS="$anon"
check "unnamed volume only: removed"                         log_has 'docker rm -f searxng'
check "unnamed volume: named, with where it was"             out_has "kept, .*$anon\(/in/searxng\)"
orphan minio ai-storage STUB_ORPHANS="minio:oldproj:false" STUB_MOUNTS_FAIL=1 REMOVE_ORPHAN_NEW_VOLUMES=1 REMOVE_ORPHAN_FORCE=1
check "mounts unreadable: stops"                             rc_nonzero
check "mounts unreadable: not removed"                       no_rm
check "mounts unreadable: says so"                           err_has 'cannot read the volumes of container minio'
# In an `if`, as deploy-phase13.sh calls it, `set -e` is off inside the function.
# shellcheck disable=SC2031  # PATH is the parent's here
for knob in STUB_MOUNTS=oldproj_grafana-data STUB_MOUNTS_FAIL=1; do
    : > "$STUB_DOCKER_LOG"
    env PATH="$STUB:$PATH" STUB_ORPHANS="caddy:oldproj:false" "$knob" \
        bash -c 'set -e; source "$0/scripts/lib/container-helpers.sh"; if remove_orphan caddy ai-caddy; then exit 0; else exit 3; fi' "$REPO" \
        > "$WORK/out" 2> "$WORK/err" && RC=0 || RC=$?
    check "called in an if, $knob: returns failure"            rc_is 3
    check "called in an if, $knob: not removed"                no_rm
done
RC=0
# shellcheck disable=SC2031
env PATH="$STUB:$PATH" STUB_ORPHANS="caddy:oldproj:false" STUB_RM_FAIL=1 \
    bash -c 'set -e; source "$0/scripts/lib/container-helpers.sh"; if remove_orphan caddy ai-caddy; then exit 0; else exit 3; fi' "$REPO" \
    > "$WORK/out" 2> "$WORK/err" || RC=$?
check "called in an if, docker rm fails: returns failure"    rc_is 3
# caddy-config holds only Caddy's autosave.
orphan caddy ai-caddy STUB_ORPHANS="caddy:oldproj:false" STUB_MOUNTS="oldproj_caddy-config"
check "caddy-config: removed"                                log_has 'docker rm -f caddy'
check "caddy-config: not listed"                             bash -c '! grep -q caddy-config "$0" "$1"' "$WORK/out" "$WORK/err"
# `docker inspect` also finds an image of the name; there is no container here.
orphan postgres ai-storage STUB_IMAGES=postgres STUB_MOUNTS_FAIL=1
check "an image of the name, no container: nothing to do"    rc_is 0
check "an image of the name: nothing removed or said"        bash -c '! grep -q "docker rm" "$0" && [ ! -s "$1" ]' "$STUB_DOCKER_LOG" "$WORK/err"
# remove_orphans looks at all of them first.
orphans() { # orphans [VAR=value ...]: minio, qdrant, postgres of ai-storage
    : > "$STUB_DOCKER_LOG"
    RC=0
    env PATH="$STUB:$PATH" "$@" bash -c 'set -e; source "$0/scripts/lib/container-helpers.sh"; remove_orphans ai-storage minio qdrant postgres' "$REPO" \
        > "$WORK/out" 2> "$WORK/err" || RC=$?
}
orphans STUB_ORPHANS="minio:oldproj:false qdrant:oldproj:true postgres:oldproj:true"
check "one of several stops it: non-zero"                    rc_nonzero
check "one of several stops it: nothing removed"             no_rm
check "...and each of those is reported"                     bash -c 'grep -q "running container qdrant" "$0" && grep -q "running container postgres" "$0"' "$WORK/err"
orphans STUB_ORPHANS="qdrant:oldproj:true postgres:oldproj:true" STUB_MOUNTS="oldproj_x-data"
check "two with volumes: one backup after all stops, said first" bash -c 'head -1 "$0" | grep -q "back up ONCE"' "$WORK/err"
check "...said once"                                         bash -c '[ "$(grep -c "back up ONCE" "$0")" = 1 ]' "$WORK/err"
orphans STUB_ORPHANS="qdrant:oldproj:true" STUB_MOUNTS="oldproj_x-data"
check "one with volumes: not said"                           bash -c '! grep -q "back up ONCE" "$0"' "$WORK/err"
orphans STUB_ORPHANS="qdrant:oldproj:true postgres:oldproj:true" STUB_MOUNTS="oldproj_x-data" REMOVE_ORPHAN_NEW_VOLUMES=1
check "volumes accepted: not said"                           bash -c '! grep -q "back up ONCE" "$0"' "$WORK/err"
orphans STUB_ORPHANS="minio:oldproj:false qdrant:oldproj:false"
check "none stops it: each removed"                          bash -c 'grep -q "docker rm -f minio" "$0" && grep -q "docker rm -f qdrant" "$0"' "$STUB_DOCKER_LOG"
check "none stops it: exits 0"                               rc_is 0
# The "would not use" test relies on this.
check "no compose file gives a volume a fixed name"          bash -c '! awk "/^[a-z]/ { v = /^volumes:/ } v && /^ +(name|external):|^  [^ ]+: *[{].*(name|external):/" "$@" | grep -q .' _ "$REAL_ROOT"/docker/compose.*.yml

# ══ phases 03, 07 and 12 report a service that is down (#291) ═════════════════
echo "deploy-phase03.sh / deploy-phase07.sh / deploy-phase12.sh"
for s in deploy-phase03.sh deploy-phase07.sh deploy-phase12.sh validate-phase07.sh; do
    sed "s#/data/#$WORK/data/#g" "$REAL_ROOT/scripts/$s" > "$REPO/scripts/$s"
done
printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/setup-storage-phase07.sh"
mkdir -p "$WORK/data/models/vllm/qwen3.8-27b-fp8" "$WORK/data/models/hf-cache" "$WORK/binph"
# a complete model: phase 03 looks for the weights that the index names, and these files
for f in config.json tokenizer.json tokenizer_config.json chat_template.jinja preprocessor_config.json \
    video_preprocessor_config.json layers-0.safetensors; do
    echo '{}' > "$WORK/data/models/vllm/qwen3.8-27b-fp8/$f"
done
echo '{"weight_map": {"a": "layers-0.safetensors"}}' > "$WORK/data/models/vllm/qwen3.8-27b-fp8/model.safetensors.index.json"
ln -sfn qwen3.8-27b-fp8 "$WORK/data/models/vllm/large"
# curl: GET /status says no loadout is active. STUB_DOWN="8081 ..." ports never
# answer; with STUB_SLOW=n each other port refuses its first n probes.
cat > "$WORK/binph/curl" <<'PHEOF'
#!/usr/bin/env bash
url=""
for a in "$@"; do case "$a" in http*) url=$a ;; esac; done
case "$url" in
  */status) echo '{"active_profile":"idle","switching":false,"running_services":[],"gpus":[]}'; exit 0 ;;
  *:8800/*) exit 0 ;;   # the loadout manager phase 07 requires
esac
port=${url#*://*:}; port=${port%%/*}
[[ " ${STUB_DOWN:-} " == *" $port "* ]] && exit 7
if [ -n "${STUB_SLOW:-}" ]; then
  n=$(cat "$STUB_SLOW_DIR/$port" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_SLOW_DIR/$port"
  [ "$n" -ge "$STUB_SLOW" ] || exit 7
fi
exit 0
PHEOF
chmod +x "$WORK/binph/curl"
export STUB_SLOW_DIR="$WORK/slow"
unset DISABLED_SERVICES JUPYTER_TOKEN
ph_env() { printf 'JUPYTER_TOKEN=%s\nLABEL_STUDIO_PASSWORD=x\n' "${1:-tok-not-a-real-secret}" > "$REPO/docker/.env"; }
ph() { # ph <script> [VAR=value ...]
    local script=$1
    shift
    rm -rf "$STUB_SLOW_DIR"; mkdir -p "$STUB_SLOW_DIR"
    run_in "$WORK/elsewhere" '' "$script" PATH="$WORK/binph:$STUB:$PATH" \
        PHASE07_TIMEOUT=12 PHASE12_TIMEOUT=12 PHASE03_MODEL_TIMEOUT=0 PHASE03_EMBED_TIMEOUT=0 "$@"
}
no_complete() { ! grep -Eq 'Deploy complete|Setup Complete' "$WORK/out"; }
log_lacks()   { ! grep -Eq -- "$1" "$STUB_DOCKER_LOG"; }

ph_env
ph deploy-phase07.sh
check "phase07: both answer: exits 0"                        rc_is 0
ph deploy-phase07.sh STUB_SLOW=2
check "phase07: slow to start: waits, exits 0"               rc_is 0
ph deploy-phase07.sh STUB_DOWN=8081
check "phase07: Label Studio down: fails"                    rc_nonzero
check "phase07: Label Studio down: names it"                 err_has 'Phase 07 FAILED: not responding: label-studio'
check "phase07: Label Studio down: not reported as complete" no_complete
ph deploy-phase07.sh STUB_DOWN=8888
check "phase07: JupyterLab down: fails and names it"         err_has 'not responding: jupyterlab'
ph deploy-phase07.sh STUB_DOWN=8081 DISABLED_SERVICES=label-studio
check "phase07: label-studio disabled: exits 0"              rc_is 0
check "phase07: label-studio disabled: not started"          log_lacks 'up -d.*label-studio'
check "phase07: label-studio disabled: jupyterlab starts"    log_has 'up -d jupyterlab$'
check "phase07: label-studio disabled: next steps say it is off" out_has 'Off on this host \(DISABLED_SERVICES'
check "phase07: label-studio disabled: no login steps"       bash -c '! grep -q "admin@local.dev" "$WORK/out"'
ph deploy-phase07.sh DISABLED_SERVICES=label-studio STUB_PS=jupyterlab
check "phase07: disabled + jupyter running: no bare up -d"   log_lacks 'compose.training.yml up'
ph_env changeme
ph deploy-phase07.sh STUB_DOWN=8888
check "phase07: token 'changeme': exits 0"                   rc_is 0
check "phase07: token 'changeme': jupyterlab not started"    log_lacks 'up -d.*jupyterlab'
check "phase07: token 'changeme': says why"                  out_has "blocked: JUPYTER_TOKEN is not set in docker/.env, or is still 'changeme'"
ph deploy-phase07.sh STUB_DOWN=8888 STUB_PS=jupyterlab
check "phase07: crash-looping on 'changeme': exits 0"        rc_is 0
check "phase07: crash-looping on 'changeme': says why"       out_has 'JupyterLab refuses to start'
ph_env
ph deploy-phase07.sh STUB_DOWN=8888 STUB_PS=jupyterlab
check "phase07: running with a good token but down: fails"   rc_nonzero

ph validate-phase07.sh DISABLED_SERVICES=label-studio STUB_DOWN=8081
check "validate-phase07: a disabled label-studio is not checked" bash -c '! grep -q "Label Studio container running" "$WORK/out"'
check "validate-phase07: ...nor its volume or port"          bash -c '! grep -qE "Label Studio (volume mounted|HTTP responding)" "$WORK/out"'
check "validate-phase07: ...and no manual Label Studio checks" bash -c '! grep -q "Label Studio login works\|from Label Studio UI" "$WORK/out"'
check "validate-phase07: ...and says so"                     out_has 'Label Studio is in DISABLED_SERVICES; not checked'
ph validate-phase07.sh
check "validate-phase07: otherwise it is"                    out_has 'Label Studio container running'
check "validate-phase07: ...with its manual checks"          out_has 'Label Studio login works'

ph deploy-phase12.sh
check "phase12: Piper answers: exits 0"                      rc_is 0
ph deploy-phase12.sh STUB_SLOW=2
check "phase12: Piper slow to start: waits, exits 0"         rc_is 0
ph deploy-phase12.sh STUB_DOWN=9099
check "phase12: Whisper absent: still exits 0"               rc_is 0
rm -f "$WORK/warnings12"
ph deploy-phase12.sh STUB_DOWN="8002 3000 9099" DEPLOY_WARNINGS_FILE="$WORK/warnings12"
check "phase12: prerequisites missing: exits 0"              rc_is 0
for w in 'vllm-4gpu not answering' 'Open WebUI not answering' 'Whisper model not found'; do
    check "phase12: noted for deploy-all.sh: $w"             grep -q "$w" "$WORK/warnings12"
done
check "phase12: Whisper STT not running is not noted"        bash -c '! grep -q "Whisper STT" "$0"' "$WORK/warnings12"
ph deploy-phase12.sh STUB_DOWN=5000
check "phase12: Piper down: fails"                           rc_nonzero
check "phase12: Piper down: names it"                        err_has 'Phase 12 FAILED: Piper is not serving'
check "phase12: Piper down: no 'Setup Complete'"             no_complete

# phase 10: a container that runs but fails its check is named too
cp "$REAL_ROOT"/scripts/deploy-phase10.sh "$REPO/scripts/"
mkdir -p "$REPO/configs/prometheus"
cp "$REAL_ROOT"/configs/prometheus/{prometheus,alerts}.yml "$REPO/configs/prometheus/"
ph deploy-phase10.sh PHASE10_TIMEOUT=1 STUB_DOWN=3001 STUB_PS="prometheus grafana node-exporter"
check "phase10: Grafana runs, does not answer: fails"        rc_nonzero
check "phase10: ...and is named under Failed services"       out_has 'grafana \(running, but its check failed\) logs'
check "phase10: ...with its log"                             log_has 'logs --tail 20 grafana'
check "phase10: ...and no log of those that answer"          log_lacks 'logs --tail 20 (prometheus|node-exporter)'
ph deploy-phase10.sh PHASE10_TIMEOUT=1 STUB_DOWN="9091 9100" STUB_PS="grafana node-exporter"
check "phase10: a stopped one is named as not running"       out_has 'prometheus \(not running\) logs'
check "phase10: ...beside a running one that fails"          out_has 'node-exporter \(running, but its check failed\) logs'
check "phase10: ...and Grafana, which answers, is not"       log_lacks 'logs --tail 20 grafana'
ph deploy-phase10.sh PHASE10_TIMEOUT=1 STUB_PS="prometheus grafana node-exporter"
check "phase10: all answer: exits 0"                         rc_is 0
check "phase10: all answer: complete"                        out_has 'Setup Complete'
check "phase10: all answer: no list of failed services"      bash -c '! grep -q "Failed services" "$0"' "$WORK/out"
check "phase10: all answer: no logs shown"                   log_lacks 'logs --tail'
ph deploy-phase10.sh PHASE10_TIMEOUT=1 STUB_DOWN=9093 STUB_PS="prometheus alertmanager grafana node-exporter"
check "phase10: Alertmanager does not answer: fails"         rc_nonzero
check "phase10: ...says so"                                  out_has 'Alertmanager not healthy after 1s'
check "phase10: ...names it under Failed services"           out_has 'alertmanager \(running, but its check failed\) logs'
check "phase10: ...with its log"                             log_has 'logs --tail 20 alertmanager'
check "phase10: ...and is not reported as complete"          no_complete
ph deploy-phase10.sh PHASE10_TIMEOUT=12 STUB_SLOW=2
check "phase10: Alertmanager slow to start: waited for"      out_has 'Alertmanager running on :9093'
ph deploy-phase10.sh PHASE10_TIMEOUT=1 STUB_DOWN="9091 9093 9100 3001" STUB_PS=
check "phase10: no container at all: fails"                  rc_nonzero
for svc in prometheus alertmanager node-exporter grafana; do
    check "phase10: no container at all: names $svc"         out_has "$svc \\(not running\\) logs"
done

ph deploy-phase03.sh
check "phase03: exits 0"                                     rc_is 0
check "phase03: no pip3 into the system Python"              bash -c '! grep -q "pip3 install" "$WORK/out"'
check "phase03: points pair A at the model it downloaded"    out_has 'ln -sfn qwen3.8-27b-fp8 .*/models/vllm/current'
check "phase03: no manual download (it needs the venv)"      bash -c '! grep -q "huggingface-cli" "$WORK/out"'
rm -f "$WORK/warnings03"
ph deploy-phase03.sh STUB_PS=vllm-4gpu STUB_DRIFT=1 DEPLOY_WARNINGS_FILE="$WORK/warnings03"
check "phase03: older config still running: exits 0"         rc_is 0
check "phase03: older config still running: noted for deploy-all.sh" grep -q "vllm-4gpu was created from an older compose config" "$WORK/warnings03"

# Which model phase 03 uses, and whether it is complete. huggingface-cli stub: logs the
# call, then puts the files of $HF_GIVES in the model folder.
V="$WORK/data/models/vllm" D="$WORK/data/models/vllm/qwen3.8-27b-fp8"
export HF_LOG="$WORK/hf.log"
printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/binph/python3"
cat > "$WORK/binph/huggingface-cli" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$HF_LOG"
while [ $# -gt 0 ]; do [ "$1" != --local-dir ] || dir=$2; shift; done
mkdir -p "$dir"
for f in ${HF_GIVES:-}; do
    case $f in
        *.index.json) echo '{"weight_map": {"a": "layers-0.safetensors", "b": "layers-1.safetensors"}}' ;;
        *) echo x ;;
    esac > "$dir/$f"
done
EOF
chmod +x "$WORK/binph/python3" "$WORK/binph/huggingface-cli"
p3() { : > "$HF_LOG"; ph deploy-phase03.sh "$@"; }
model() { # model <name> <file...>: a model folder with an index that names two weight files
    local d="$V/$1" f; shift
    rm -rf "$d"; mkdir -p "$d"; echo '{}' > "$d/config.json"
    echo '{"weight_map": {"a": "layers-0.safetensors", "b": "layers-1.safetensors", "c": "layers-0.safetensors"}}' \
        > "$d/model.safetensors.index.json"
    for f in "$@" $SMALL; do echo x > "$d/$f"; done
}
SMALL="tokenizer.json tokenizer_config.json chat_template.jinja preprocessor_config.json video_preprocessor_config.json"
ALL="config.json model.safetensors.index.json layers-0.safetensors layers-1.safetensors $SMALL"
downloads() { [ "$(grep -c '^download Qwen/Qwen3.8-27B-FP8 ' "$HF_LOG")" = "$1" ]; }
slot_is() { [ "$(readlink "$V/large")" = "$1" ]; }

model qwen3.8-27b-fp8 layers-0.safetensors layers-1.safetensors
p3
check "phase03 model: complete: exits 0, no download"         bash -c '[ "$RC" = 0 ] && ! [ -s "$HF_LOG" ]'
model qwen3.8-27b-fp8 layers-0.safetensors
p3 HF_GIVES=layers-1.safetensors
check "phase03 model: half downloaded: downloads the rest"    downloads 1
check "phase03 model: half downloaded: exits 0"               rc_is 0
check "phase03 model: half downloaded: says what is missing"  out_has 'is incomplete: layers-1.safetensors is missing'
model qwen3.8-27b-fp8 layers-0.safetensors
p3
check "phase03 model: still not complete: fails"              rc_nonzero
check "phase03 model: still not complete: starts nothing"     log_lacks 'up -d'
rm -rf "$D"; mkdir -p "$D"; echo '{}' > "$D/config.json"
p3 HF_GIVES="$ALL"
check "phase03 model: only config.json: downloads"            downloads 1
# How the real download stops: most weights are there, the index that lists them is not.
model qwen3.8-27b-fp8 layers-0.safetensors; rm "$D/model.safetensors.index.json"
p3 HF_GIVES="$ALL"
check "phase03 model: weights but no index: downloads the rest" bash -c '[ "$RC" = 0 ] && [ -s "$HF_LOG" ]'
model qwen3.8-27b-fp8 layers-0.safetensors layers-1.safetensors; rm "$D/tokenizer.json"
p3 HF_GIVES="$ALL"
check "phase03 model: no tokenizer: downloads the rest"       bash -c '[ "$RC" = 0 ] && [ -s "$HF_LOG" ]'
rm -rf "$D"; rm -f "$V/large"
p3 HF_GIVES="$ALL"
check "phase03 model: first deploy: downloads, sets the slot" bash -c '[ "$RC" = 0 ] && [ -s "$HF_LOG" ] && [ "$(readlink "$1/large")" = qwen3.8-27b-fp8 ]' _ "$V"
touch "$D/.downloading"
p3
check "phase03 model: the UI is downloading it: stops"        rc_nonzero
check "phase03 model: the UI is downloading it: no second download" downloads 0
check "phase03 model: unfinished download: says resume or delete" eval 'err_has "cancelled or failed, resume it on" && err_has "the Models page, or delete the unfinished model there. Then run this script again"'
rm -rf "$D"

model my-model layers-0.safetensors layers-1.safetensors
ln -sfn my-model "$V/large"
p3
check "phase03 slot: another model: exits 0"                  rc_is 0
check "phase03 slot: another model: kept"                     slot_is my-model
check "phase03 slot: another model: says so"                  out_has 'Keeping the model you have set: .*large -> my-model'
check "phase03 slot: another model: default not downloaded"   downloads 0
check "phase03 slot: another model: no pair A hint for a model that is not there" bash -c '! grep -q "ln -sfn" "$WORK/out"'
check "phase03 slot: another model: says how to load the default" out_has 'docker restart vllm-4gpu'
bad_link() { # bad_link <description> <target>
    ln -sfn "$2" "$V/large"
    p3
    check "phase03 slot: $1: stops before it starts anything" bash -c '[ "$RC" != 0 ] && ! grep -q "up -d" "$STUB_DOCKER_LOG"'
    check "phase03 slot: $1: says why, keeps the link"        bash -c 'grep -q "vLLM cannot reach the model" "$WORK/err" && [ "$(readlink "$1/large")" = "$2" ]' _ "$V" "$2"
}
bad_link "absolute link" "$V/my-model"
bad_link "link that leaves the folder and comes back" "../vllm/my-model"
mv "$V/my-model" "$WORK/data/elsewhere-model"; ln -s "$WORK/data/elsewhere-model" "$V/registered"
bad_link "registered model outside the folder" registered
rm "$V/registered"; mv "$WORK/data/elsewhere-model" "$V/my-model"; ln -sfn my-model "$V/large"
for files in "model-00001-of-00002.safetensors:in several parts" "training_args.bin:no weight files" \
    "model.safetensors:" "pytorch_model.bin:" "params.json consolidated.safetensors:"; do
    rm -rf "$V/my-model"; mkdir "$V/my-model"; echo '{}' > "$V/my-model/config.json"
    for f in ${files%%:*}; do echo x > "$V/my-model/$f"; done
    p3
    if [ -n "${files#*:}" ]; then
        check "phase03 slot: no index, ${files%%:*}: refused" bash -c '[ "$RC" != 0 ] && grep -q "$1" "$WORK/err"' _ "${files#*:}"
    else
        check "phase03 slot: no index, ${files%%:*}: accepted" rc_is 0
    fi
done
model my-model layers-0.safetensors layers-1.safetensors
rm "$V/my-model/layers-1.safetensors"
p3
check "phase03 slot: another model, incomplete: fails"        rc_nonzero
check "phase03 slot: another model, incomplete: says why, keeps the slot" bash -c 'grep -q "layers-1.safetensors is missing" "$WORK/err" && [ "$(readlink "$1/large")" = my-model ]' _ "$V"
rm -rf "$V/my-model"
p3 HF_GIVES="$ALL"
check "phase03 slot: its model is gone: says so, uses the default" bash -c '[ "$RC" = 0 ] && grep -q "points to my-model, which does not exist" "$WORK/err" && [ "$(readlink "$1/large")" = qwen3.8-27b-fp8 ]' _ "$V"
rm -f "$V/large"; mkdir "$V/large"; echo '{}' > "$V/large/config.json"; echo x > "$V/large/model.safetensors"
p3
check "phase03 slot: a real folder: kept, no link put inside" bash -c '[ "$RC" = 0 ] && [ ! -L "$1/large" ] && [ ! -e "$1/large/qwen3.8-27b-fp8" ]' _ "$V"
rm -rf "$V/large"; ln -s qwen3.8-27b-fp8 "$V/large"
rm -f "$WORK/binph/python3" "$WORK/binph/huggingface-cli"

sed "s#/data/#$WORK/data/#g" "$REAL_ROOT/scripts/deploy-phase04.sh" > "$REPO/scripts/deploy-phase04.sh"
touch "$REPO/docker/compose.studio.yml"
mkdir -p "$WORK/data/models/comfyui/checkpoints" "$WORK/data/outputs/comfyui"
ph deploy-phase04.sh
check "phase04: exits 0"                                     rc_is 0
check "phase04: sets up hf-hub before any huggingface-cli"   bash -c '[ "$(grep -m1 -E "ensure_hf_hub|huggingface-cli (download|login)" "$0" | grep -c ensure_hf_hub)" = 1 ]' "$WORK/out"
hint=$(sed -n 's/^ *\(source ".*hf-hub.sh" && ensure_hf_hub\)$/\1/p' "$WORK/out")
printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/binph/python3"
cp "$WORK/binph/python3" "$WORK/binph/huggingface-cli"
chmod +x "$WORK/binph/python3" "$WORK/binph/huggingface-cli"
check "phase04: the printed venv command runs"               bash -c '[ -n "$1" ] && PATH="$2:$PATH" bash -c "$1"' _ "$hint" "$WORK/binph"
rm -f "$WORK/binph/python3" "$WORK/binph/huggingface-cli"
rm -f "$REPO/docker/.env"

# ══ runbook ═══════════════════════════════════════════════════════════════════
echo "runbook deploy-integration-2026-11.md"
RUNBOOK="$REAL_ROOT/docs/runbooks/deploy-integration-2026-11.md"
line_of() { grep -n -m1 -- "$1" "$RUNBOOK" | cut -d: -f1; }
before() { local a b; a=$(line_of "$1"); b=$(line_of "$2"); [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ]; }
check "step 6 renders init.sql before storage is brought up"  before 'init-secrets.sh --render-postgres-init' 'up -d --no-deps postgres qdrant minio'
check "step 6 renders searxng settings before the web UI up"  before 'init-secrets.sh --render-searxng' 'up -d --no-deps searxng open-webui'
check "step 6 guards against init.sql being a directory"      grep -q 'sudo rmdir' "$RUNBOOK"
check "step 6 warns against a bare init-secrets.sh run"       grep -q 'Never run `scripts/init-secrets.sh` without an argument' "$RUNBOOK"

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
