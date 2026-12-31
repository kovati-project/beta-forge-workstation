#!/usr/bin/env bash
# scripts/predeploy-check.sh: the "Keys in docker/.env.example missing" section, the
# container table and the exit status when something cannot be checked.
# Runs the real script from a scratch copy of the repo layout with a stub `docker`
# (no containers unless a case lists some) and a stub `sort` whose order differs from comm's unless LC_ALL=C.
# That is what a host whose sort and comm disagree about the locale does: comm
# failed with "input is not in sorted order" and the script stopped with no list.
#
# Usage: bash scripts/tests/test-predeploy-env-keys.sh   (exit 0 = all passed)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
PASS=0; FAIL=0
check() { if eval "$2"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "FAIL: $1"; echo "$out"; fi; }

mkdir -p "$TMP/repo/scripts" "$TMP/repo/docker" "$TMP/bin"
cp "$REPO/scripts/predeploy-check.sh" "$TMP/repo/scripts/"
cp -R "$REPO/scripts/lib" "$TMP/repo/scripts/"
cp "$REPO"/docker/compose.*.yml "$TMP/repo/docker/"
printf 'MCP_A=\nMCPB=\n# OPTIONAL_KEY=x\nZED=\n' > "$TMP/repo/docker/.env.example"
printf '#!/bin/sh\n[ "$1" = version ] && echo 28.0.1\n[ "$1" = compose ] && echo "{}"\nexit 0\n' > "$TMP/bin/docker"
real_sort="$(command -v sort)"
cat > "$TMP/bin/sort" <<EOF
#!/bin/sh
[ "\${LC_ALL:-}" = C ] && exec "$real_sort" "\$@"
exec "$real_sort" -r "\$@"
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/sort"
# The script runs with PATH set to the stub dir alone: the tools it needs are linked
# there, and anything that would reach the host is a stub that fails.
for c in bash sh env cat cmp dirname basename sed grep find head mktemp mv rm tr wc printenv comm awk python3 id stat timeout sleep; do
    ln -s "$(command -v "$c")" "$TMP/bin/$c"
done
guard() { printf '#!/bin/sh\nexit 127\n' > "$TMP/bin/$1"; chmod +x "$TMP/bin/$1"; }
HOST_CMDS="sudo curl wget gpg apt apt-get systemctl mc ssh nvidia-smi"
for c in $HOST_CMDS; do guard "$c"; done
for c in docker $HOST_CMDS; do
    [[ -x "$TMP/bin/$c" && "$(PATH="$TMP/bin" command -v "$c")" == "$TMP/bin/$c" ]] \
        || { echo "ABORT: $c does not resolve to its stub" >&2; exit 1; }
done
run() { out="$(env -u LC_ALL PATH="$TMP/bin" bash "$TMP/repo/scripts/predeploy-check.sh" 2>&1)"; rc=$?; }

printf 'ZED=1\nMCP_A=1\n' > "$TMP/repo/docker/.env"
run
check "missing keys: exit 0"              '[ "$rc" = 0 ]'
check "missing keys: MCPB listed"         'grep -qx "  MCPB" <<<"$out"'
check "missing keys: optional key listed" 'grep -qx "  OPTIONAL_KEY" <<<"$out"'
check "missing keys: present ones are not" '! grep -qE "^  (ZED|MCP_A)$" <<<"$out"'
check "missing keys: no comm complaint"   '! grep -q "sorted order" <<<"$out"'

printf 'ZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
run
check "nothing missing: exit 0"      '[ "$rc" = 0 ]'
check "nothing missing: says none"   'grep -qx "  none" <<<"$out"'

# `export KEY=`, indentation and spaces around `=` assign a key, as for the reader in
# lib/env-file.sh (follow-up to #499). A commented line does not; values stay unprinted.
printf 'export ZED=fake-v1\n  MCP_A = fake-v2\n\texport   MCPB=fake-v3\n OPTIONAL_KEY=fake-v4\r\n' \
    > "$TMP/repo/docker/.env"
run
check "export/indented: exit 0"            '[ "$rc" = 0 ]'
check "export/indented: nothing is missing" 'grep -qx "  none" <<<"$out"'
check "export/indented: no value printed"   '! grep -q "fake-v" <<<"$out"'
printf 'ZED=1\nMCP_A=1\n# export MCPB=fake-v5\nexportOPTIONAL_KEY=fake-v6\n' > "$TMP/repo/docker/.env"
run
check "commented export is still missing"  'grep -qx "  MCPB" <<<"$out"'
check "exportKEY is another key"           'grep -qx "  OPTIONAL_KEY" <<<"$out"'

# Apps without an owner and an open API are listed (#579), without changing the exit status.
check "owners: nothing runs, all skipped" '[ "$(grep -c "^  skipped .*: not running" <<<"$out")" = 5 ]'
cp "$TMP/bin/docker" "$TMP/docker.keep"
printf '#!/bin/sh\n[ "$1" = version ] && echo 28.0.1\n[ "$1" = compose ] && echo "{}"\n[ "$1" = inspect ] && [ "$2" = -f ] && [ "$3" = "{{.State.Running}}" ] && echo true\n[ "$4 $5" = "authentik-postgres psql" ] && exec python3 -I -B "$AK_STUB" "$@"\nexit 0\n' > "$TMP/bin/docker"
export AK_STUB="$REPO/scripts/tests/fixtures/authentik_db.py" STUB_AK_CASE=open
cat > "$TMP/bin/curl" <<'EOF'
#!/bin/sh
for u; do :; done
case "$u" in
  *flows/executor*|*:9080/setup*|*:9080/if/*) echo "$u" >> "$STUB_AK_ASKED" ;;
esac
case "$u" in
  */schedule)      printf 200 ;;
  */rest/settings) printf '{"showSetupOnFirstLoad":true}\n200' ;;
  */api/config)    printf '{"status":true}\n200' ;;
  *)               printf '\n503' ;;
esac
EOF
chmod +x "$TMP/bin/curl"
export STUB_AK_ASKED="$TMP/ak-asked"
# the containers run: the roles need a password, or they count as not tested
printf 'LANGFUSE_DB_PASSWORD=fake-pw\nDIFY_DB_PASSWORD=fake-pw\n' >> "$TMP/repo/docker/.env"
run
check "owners: exit status unchanged"  '[ "$rc" = 0 ]'
check "owners: unclaimed app is OPEN"  'grep -q "^  OPEN  *n8n: has no owner" <<<"$out"'
check "owners: Authentik without an owner is OPEN" \
    'grep -q "^  OPEN  *Authentik: has no owner account yet: create it at http://[^ ]*:9080/if/flow/initial-setup/$" <<<"$out"'
check "owners: open API is OPEN"       'grep -q "^  OPEN  *Loadout Manager API: answers without a key" <<<"$out"'
check "owners: claimed app is ok"      'grep -q "^  ok  *Open WebUI: has an owner" <<<"$out"'
check "owners: 503 is unknown"         'grep -q "^  unknown  *Dify: cannot tell.*HTTP 503" <<<"$out"'
check "owners: names the runbook"      'grep -q "fix: docs/troubleshooting-runbook.md" <<<"$out"'
export STUB_AK_CASE=owned
run
check "owners: Authentik with an owner is ok" '[ "$rc" = 0 ] && grep -q "^  ok  *Authentik: has an owner account$" <<<"$out"'
export STUB_AK_CASE=member
run
check "owners: Authentik with no clear answer is unknown" '[ "$rc" = 0 ] && grep -q "^  unknown  *Authentik: cannot tell" <<<"$out"'
check "owners: no request to Authentik's setup pages" '[ ! -s "$STUB_AK_ASKED" ]'
printf '#!/bin/sh\ncase "$*" in *schedule) ;; *) echo ;; esac\nprintf 000\nexit 7\n' > "$TMP/bin/curl"
run
check "owners: unreachable apps do not end the list" '[ "$rc" = 0 ] && [ "$(grep -c "^  unknown .*: cannot tell.*HTTP 000" <<<"$out")" = 4 ] && grep -q "^  unknown  *Authentik: cannot tell" <<<"$out"'
unset AK_STUB STUB_AK_CASE STUB_AK_ASKED
mv "$TMP/docker.keep" "$TMP/bin/docker"; guard curl

# A value that is not valid UTF-8 does not end up in the key's name under a UTF-8 locale.
printf 'ZED=fake\xff\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
LC_CTYPE=C.UTF-8 run
check "non-UTF-8 value: nothing is missing" 'grep -qx "  none" <<<"$out"'

# A UTF-8 BOM does not hide the first key; a line inside a quoted value assigns nothing.
printf '\xEF\xBB\xBFZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
run
check "BOM: exit 0"              '[ "$rc" = 0 ]'
check "BOM: nothing is missing"  'grep -qx "  none" <<<"$out"'
printf 'ZED=1\nMCP_A="x\nMCPB=fake-v7\n"\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
run
check "quoted block: exit 0"                   '[ "$rc" = 0 ]'
check "quoted block: a key inside is missing"  'grep -qx "  MCPB" <<<"$out"'
check "quoted block: no value printed"         '! grep -q "fake-v" <<<"$out"'

# Compose also reads a second assignment on a line and `KEY: value`: those are not missing.
printf 'ZED="1" MCP_A=fake-v8\nX="a\nb" MCPB=fake-v9\nOPTIONAL_KEY: fake-v10\n' > "$TMP/repo/docker/.env"
run
check "second assignments: exit 0"              '[ "$rc" = 0 ]'
check "second assignments: nothing is missing"  'grep -qx "  none" <<<"$out"'
check "second assignments: no value printed"    '! grep -q "fake-v" <<<"$out"'
printf 'ZED="1" X=MCP_A=fake\nMCPB=x OPTIONAL_KEY=fake\n' > "$TMP/repo/docker/.env"
run
check "part of a value: still missing"          'grep -qx "  MCP_A" <<<"$out" && grep -qx "  OPTIONAL_KEY" <<<"$out"'

# A write of the env file that did not finish is reported and fails the check (#561).
printf 'ZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
printf 'ZED=1\nMCP_A=fake-v11\n' > "$TMP/repo/docker/.env.bak-write-abc123"
run
check "unfinished write: exit 1"           '[ "$rc" = 1 ]'
check "unfinished write: reported"         'grep -q "^UNFINISHED WRITE: .*docker/\.env: a write of it did not finish" <<<"$out"'
check "unfinished write: the report goes on" 'grep -qx "  none" <<<"$out"'
check "unfinished write: no value printed" '! grep -q "fake-v" <<<"$out"'
check "unfinished write: nothing removed"  '[ -f "$TMP/repo/docker/.env.bak-write-abc123" ]'
rm "$TMP/repo/docker/.env"
run
check "no env file, only the copy: reported, exit 2" '[ "$rc" = 2 ] && grep -q "^UNFINISHED WRITE: " <<<"$out"'
rm "$TMP/repo/docker/.env.bak-write-abc123"

# A container of a service the host opted out of (DISABLED_SERVICES, #24) is not
# RECREATE: the deploy scripts neither start nor recreate it.
cp "$TMP/bin/docker" "$TMP/docker.keep"
cat > "$TMP/bin/docker" <<STUB
#!/bin/sh
[ "\$1" != version ] || { [ "\${STUB_VERSION-28.0.1}" ] || exit 1; echo "\${STUB_VERSION-28.0.1}"; exit 0; }
case "\$*" in
  *"config --services"*) case "\$*" in *compose.training.yml*) echo label-studio ;; esac ;;
  *"config --format json"*) case "\$*" in
      *compose.training.yml*) echo '{"name":"ai-training","services":{"label-studio":{"container_name":"label-studio"}}}' ;;
      *) echo '{}' ;;
    esac ;;
  *"config --hash"*) echo "label-studio new-hash" ;;
  "ps -a --format"*) echo "label-studio|\${STUB_PROJECT:-ai-training}|label-studio|$TMP/repo/docker|old-hash|\${STUB_STATE:-exited}" ;;
esac
exit 0
STUB
ls_run() { out="$(env -u LC_ALL -u DISABLED_SERVICES PATH="$TMP/bin" bash "$TMP/repo/scripts/predeploy-check.sh" "$@" 2>&1)"; rc=$?; }
printf 'ZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
ls_run
check "label-studio enabled, config changed: RECREATE" 'grep -qE "^RECREATE +label-studio " <<<"$out"'
printf 'DISABLED_SERVICES=openhands, label-studio  # not on this host\n' >> "$TMP/repo/docker/.env"
ls_run
check "label-studio disabled: exit 0"            '[ "$rc" = 0 ]'
check "label-studio disabled: listed as disabled" 'grep -qE "^disabled +label-studio +ai-training +\(exited\) in DISABLED_SERVICES" <<<"$out"'
check "label-studio disabled: not RECREATE"      '! grep -qE "^RECREATE +label-studio " <<<"$out"'
ls_run --env-file "$TMP/repo/docker/.env.example"
check "--env-file without the line: RECREATE"   'grep -qE "^RECREATE +label-studio " <<<"$out"'
# Opting out stops nothing, and update.sh still updates a container that is in use
# (`docker ps`: running, restarting or paused), so it is checked like any other.
for st in running restarting paused; do
    STUB_STATE=$st ls_run
    check "label-studio disabled but $st: RECREATE"       'grep -qE "^RECREATE +label-studio .*in DISABLED_SERVICES but $st: update.sh still updates it" <<<"$out"'
    check "label-studio disabled but $st: not 'disabled'" '! grep -qE "^disabled +label-studio " <<<"$out"'
done
for st in exited created dead; do
    STUB_STATE=$st ls_run
    check "label-studio disabled and $st: disabled" 'grep -qE "^disabled +label-studio +ai-training +\($st\)" <<<"$out"'
done
STUB_STATE=running STUB_PROJECT=docker ls_run
check "disabled but running in another project: MISMATCH, exit 1" '[ "$rc" = 1 ] && grep -qE "^MISMATCH +label-studio " <<<"$out"'
STUB_STATE=exited STUB_PROJECT=docker ls_run
check "disabled, stopped, another project: disabled, exit 0" '[ "$rc" = 0 ] && grep -qE "^disabled +label-studio +docker " <<<"$out"'
mv "$TMP/docker.keep" "$TMP/bin/docker"

# What cannot be checked fails the check: the deploy runbooks rely on the exit status.
# STUB_BROKEN / STUB_BAD_JSON / STUB_BAD_HASH name a compose file whose `config` call
# fails (with a value on stderr, as compose can quote one), STUB_PS_FAIL fails `ps`.
cp "$TMP/bin/docker" "$TMP/docker.keep"
cat > "$TMP/bin/docker" <<STUB
#!/bin/sh
[ "\$1" != version ] || { [ "\${STUB_VERSION-28.0.1}" ] || exit 1; echo "\${STUB_VERSION-28.0.1}"; exit 0; }
boom() { echo "invalid interpolation: fake-secret-v12" >&2; exit 15; }
file=none
for a; do case "\$a" in */compose.*.yml) file=\${a##*/} ;; esac; done
case "\$*" in
  *"config --services"*)
    [ "\$file" != "\${STUB_BROKEN:-}" ] || boom
    case "\$file" in compose.auth.yml|compose.storage.yml) echo postgres ;; esac ;;
  *"config --format json"*)
    [ "\$file" != "\${STUB_BAD_JSON:-}" ] || boom
    case "\$file" in
      compose.auth.yml) echo '{"name":"ai-auth","services":{"postgres":{"container_name":"authentik-postgres"}}}' ;;
      compose.storage.yml) echo '{"name":"ai-storage","services":{"postgres":{"container_name":"postgres"}}}' ;;
      *) echo '{}' ;;
    esac ;;
  *"config --hash"*)
    [ "\$file" != "\${STUB_BAD_HASH:-}" ] || boom
    echo "postgres same-hash" ;;
  "ps -a --format"*)
    [ -z "\${STUB_PS_FAIL:-}" ] || { echo "permission denied on the docker socket" >&2; exit 1; }
    echo "authentik-postgres|ai-auth|postgres|$TMP/repo/docker|same-hash|running"
    echo "postgres|ai-storage|postgres|$TMP/repo/docker|same-hash|running" ;;
esac
exit 0
STUB
printf 'ZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
ls_run --all
check "all render: exit 0"           '[ "$rc" = 0 ]'
check "all render: both unchanged"   '[ "$(grep -cE "^unchanged " <<<"$out")" = 2 ]'
check "all render: nothing unchecked" '! grep -q "NOT-CHECKED" <<<"$out"'
for broken in STUB_BROKEN STUB_BAD_JSON; do
    export "$broken=compose.auth.yml"
    ls_run --all
    unset "$broken"
    check "$broken: exit 1"                  '[ "$rc" = 1 ]'
    check "$broken: names the file"          'grep -q "^NOT-CHECKED: docker/compose.auth.yml does not render" <<<"$out"'
    check "$broken: says how to see why"     'grep -q "see why: docker compose .*compose.auth.yml.*config --quiet" <<<"$out"'
    check "$broken: its container unchecked" 'grep -qE "^NOT-CHECKED +authentik-postgres .*compose.auth.yml" <<<"$out"'
    check "$broken: no false MISMATCH"       '! grep -q "MISMATCH" <<<"$out"'
    check "$broken: others still compared"   'grep -qE "^unchanged +postgres " <<<"$out"'
    check "$broken: the report goes on"      'grep -q "^Owner accounts" <<<"$out"'
    check "$broken: no value printed"        '! grep -q "fake-secret" <<<"$out"'
done
# A broken file with no container of its own still fails the check.
STUB_BROKEN=compose.training.yml ls_run --all
check "file without containers: exit 1"      '[ "$rc" = 1 ]'
check "file without containers: named"       'grep -q "^NOT-CHECKED: docker/compose.training.yml does not render" <<<"$out"'
check "file without containers: rest as is"  '[ "$(grep -cE "^unchanged " <<<"$out")" = 2 ]'
STUB_BAD_HASH=compose.auth.yml ls_run --all
check "hash fails: exit 1"            '[ "$rc" = 1 ]'
check "hash fails: names the file"    'grep -qE "^NOT-CHECKED +authentik-postgres +ai-auth +compose.auth.yml does not render" <<<"$out"'
check "hash fails: others compared"   'grep -qE "^unchanged +postgres " <<<"$out"'
check "hash fails: no value printed"  '! grep -q "fake-secret" <<<"$out"'
STUB_PS_FAIL=1 ls_run
check "docker ps fails: exit 1"        '[ "$rc" = 1 ]'
check "docker ps fails: says so"       'grep -q "^NOT-CHECKED: cannot list containers" <<<"$out"'
check "docker ps fails: report goes on" 'grep -q "^Owner accounts" <<<"$out"'
check "no tool missing from the stub dir" '! grep -q "command not found" <<<"$out"'
mv "$TMP/docker.keep" "$TMP/bin/docker"

# A container of no compose file's project is matched by its service name only when
# its name is one our files create: a container_name, or <project>-<service>-N of one
# of our projects. Another app's `postgres` or `redis` service is not ours to remove.
# Like compose, the stub leaves a service with a profile out without --profile.
cp "$TMP/bin/docker" "$TMP/docker.keep"
cat > "$TMP/bin/docker" <<STUB
#!/bin/sh
[ "\$1" != version ] || { [ "\${STUB_VERSION-28.0.1}" ] || exit 1; echo "\${STUB_VERSION-28.0.1}"; exit 0; }
file=none
for a; do case "\$a" in */compose.*.yml) file=\${a##*/} ;; esac; done
case "\$*" in
  *"config --services"*)
    case "\$file" in compose.auth.yml) printf 'postgres\nredis\n' ;; compose.storage.yml) echo postgres ;;
      compose.voice.yml) echo piper ;; esac ;;
  *"config --format json"*)
    case "\$file" in
      compose.auth.yml) echo '{"name":"ai-auth-stack","services":{"postgres":{"container_name":"authentik-postgres"},"redis":{"container_name":"authentik-redis"}}}' ;;
      compose.storage.yml) echo '{"name":"ai-storage","services":{"postgres":{"container_name":"postgres"}}}' ;;
      compose.voice.yml) case "\$*" in
          *"--profile *"*) echo '{"name":"ai-voice","services":{"piper":{"container_name":"piper"}}}' ;;
          *) echo '{"name":"ai-voice","services":{}}' ;;
        esac ;;
      *) echo '{}' ;;
    esac ;;
  "ps -a --format"*)
    for c in \$STUB_PS; do echo "\${c}|$TMP/repo/docker|h|running"; done ;;
  inspect*Mounts*)
    [ -z "\${STUB_MOUNTS_FAIL:-}" ] || exit 1
    [ -z "\${STUB_MOUNTS:-}" ] || echo "\$STUB_MOUNTS /in/it" ;;
esac
exit 0
STUB
printf 'ZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
# name|project|service of each
ps_run() { STUB_PS="$*" ls_run; }
# Other apps: compose's default names, their own container_name, and a project that
# is called like our folder (our files have never had a service without container_name).
for c in "shop-postgres-1|shop|postgres" "shop-redis-1|shop|redis" "cache|shop|redis" \
         "docker-postgres-1|docker|postgres" "shop-postgres-1|ai-storage-old|postgres" \
         "ai-storage-redis-cache|ai-storage|redis" "shop-redis-1|ai-storage|redis"; do
    ps_run "$c"
    check "not ours ($c): exit 0"        '[ "$rc" = 0 ]'
    check "not ours ($c): not MISMATCH"  '! grep -qE "MISMATCH|remove this container" <<<"$out"'
    check "not ours ($c): listed"        'grep -qE "^NOT-IN-REPO +${c%%|*} .*not ours: no compose file creates a container of this name" <<<"$out"'
done
# Leftovers of ours are still found, each by the file that creates that name. So is
# another app's container under one of our container_names, which `up` would clash
# with: the name does not say whose it is, so the advice is to look first.
for c in "authentik-redis|docker|redis|compose.auth.yml" "authentik-postgres|docker|postgres|compose.auth.yml" \
         "postgres|docker|postgres|compose.storage.yml" "piper|docker|piper|compose.voice.yml" \
         "postgres|shop|postgres|compose.storage.yml"; do
    ps_run "${c%|*}"
    f=${c##*|} s=${c%|*}; s=${s##*|}
    check "our name ($c): exit 1"   '[ "$rc" = 1 ]'
    check "our name ($c): MISMATCH" 'grep -qE "^MISMATCH +${c%%|*} .* takes the name our .$s. needs \($f, project .ai-[a-z-]+.\)" <<<"$out"'
    check "our name ($c): look first, rename another app'\''s" 'grep -q "look before .up.: if it is our leftover remove it, if it is another app.s rename it" <<<"$out"'
    check "our name ($c): no bare removal advice" '! grep -q "remove this container" <<<"$out"'
done
# A default name in our own project is ours for certain.
ps_run "ai-storage-redis-1|ai-storage|redis"
check "our default name: exit 1"   '[ "$rc" = 1 ]'
check "our default name: MISMATCH" 'grep -qE "^MISMATCH +ai-storage-redis-1 .*compose.auth.yml declares project .ai-auth-stack.; remove this container" <<<"$out"'
ps_run "shop-mail-1|shop|mail"
check "a service of no file: as before" 'grep -qE "^NOT-IN-REPO +shop-mail-1 .*no compose file defines .mail." <<<"$out"'

# A volume that the new container would not use is said with the MISMATCH.
# The checks are strings that check() evals.
# shellcheck disable=SC2016
{
STUB_MOUNTS=docker_postgres-data ps_run "postgres|docker|postgres"
check "old volume: named in the note" 'grep -qE "^MISMATCH +postgres .*a new one would not use the data in docker_postgres-data: back up first: sudo bash scripts/backup.sh" <<<"$out"'
STUB_MOUNTS=ai-storage_postgres-data ps_run "postgres|docker|postgres"
check "the volume the new one uses: not said" 'grep -qE "^MISMATCH +postgres " <<<"$out" && ! grep -qE "would not use|cannot be read" <<<"$out"'
STUB_MOUNTS_FAIL=1 ps_run "postgres|docker|postgres"
check "mounts unreadable: said" 'grep -qE "^MISMATCH +postgres .*its volumes cannot be read" <<<"$out"'
}

# mcp-fetch and mcp-browser need the isolated gateway mode of Docker 28 (#68).
for v in 28.0.0 29.1.3-ce; do
    STUB_VERSION=$v ps_run
    check "Docker $v: exit 0, nothing said" '[ "$rc" = 0 ] && ! grep -qE "DOCKER TOO OLD|NOT-CHECKED" <<<"$out"'
done
STUB_VERSION=27.5.1 ps_run
check "Docker 27: exit 1"             '[ "$rc" = 1 ]'
check "Docker 27: says who needs 28"  'grep -q "^DOCKER TOO OLD: mcp-fetch and mcp-browser: Docker 28 or newer" <<<"$out"'
check "Docker 27: the report goes on" 'grep -q "^Owner accounts" <<<"$out"'
for v in "" unknown; do
    STUB_VERSION=$v ps_run
    check "Docker version \"$v\": exit 1, not checked" '[ "$rc" = 1 ] && grep -q "^NOT-CHECKED: Docker.s version" <<<"$out"'
done
printf 'DISABLED_SERVICES=mcp-fetch\n' >> "$TMP/repo/docker/.env"
STUB_VERSION=27.5.1 ps_run
check "one opted out, Docker 27: the other needs it" '[ "$rc" = 1 ] && grep -q "^DOCKER TOO OLD: mcp-browser:" <<<"$out"'
printf 'DISABLED_SERVICES=mcp-fetch,mcp-browser\n' >> "$TMP/repo/docker/.env"
for v in 27.5.1 ""; do
    STUB_VERSION=$v ps_run
    check "both opted out, Docker \"$v\": exit 0" '[ "$rc" = 0 ] && ! grep -qE "DOCKER TOO OLD|NOT-CHECKED" <<<"$out"'
done
for st in running restarting paused exited; do
    # ps_run lists its containers as running
    sed "s/|h|running/|h|$st/" "$TMP/bin/docker" > "$TMP/docker.st"; cp "$TMP/bin/docker" "$TMP/docker.run"
    cat "$TMP/docker.st" > "$TMP/bin/docker"
    STUB_VERSION=27.5.1 ps_run "mcp-browser|ai-agentic|mcp-browser"
    cat "$TMP/docker.run" > "$TMP/bin/docker"
    if [ "$st" = exited ]; then
        check "opted out and $st, Docker 27: nothing said" '! grep -q "DOCKER TOO OLD" <<<"$out"'
    else
        check "opted out but $st, Docker 27: exit 1" '[ "$rc" = 1 ] && grep -q "^DOCKER TOO OLD: mcp-browser:" <<<"$out"'
    fi
done
mv "$TMP/docker.keep" "$TMP/bin/docker"

# An option that takes a value, given without one, is a usage error.
for args in "--env-file" "--all --env-file" "--env-file="; do
    # shellcheck disable=SC2086  # one argument per word
    ls_run $args
    check "$args: exit 2"      '[ "$rc" = 2 ]'
    check "$args: no bash error" '! grep -q "unbound variable" <<<"$out"'
done
ls_run --env-file
check "--env-file: says what it needs" 'grep -q "^--env-file needs a file" <<<"$out"'
ls_run --env-file ""
check "--env-file \"\": exit 2, the same message" '[ "$rc" = 2 ] && grep -q "^--env-file needs a file" <<<"$out"'

# A Docker that does not answer: asked once, NOT-CHECKED, exit 1. The outer limit only
# keeps a script without one from holding the test.
cp "$TMP/bin/docker" "$TMP/docker.keep"
cat > "$TMP/bin/docker" <<STUB
#!/bin/sh
echo "\$*" >> "\$STUB_DOCKER_LOG"
[ -z "\${STUB_PS_FAIL:-}" ] || { [ "\$1" != ps ] || exit 1; }
[ "\${STUB_HANG:-}" != "\$1" ] && [ "\${STUB_HANG:-}" != all ] || exec sleep 300
[ "\$1" != version ] || echo 28.0.1
[ "\$1" != compose ] || echo "{}"
exit 0
STUB
printf 'ZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
# The limit per docker call here. Every call that is meant to answer has to do so in
# it, also on a busy machine; the runs go side by side, so it is waited for only once.
# start NAME VAR=val...: one run in the background. took NAME: check that one now.
start() {
    local name=$1; shift
    : > "$TMP/$name.calls"
    {
        env -u LC_ALL PATH="$TMP/bin" STUB_DOCKER_LOG="$TMP/$name.calls" DOCKER_CALL_TIMEOUT=5 "$@" \
            "$(command -v timeout)" 60 bash "$TMP/repo/scripts/predeploy-check.sh" > "$TMP/$name.out" 2>&1
        echo "$?" > "$TMP/$name.rc"
    } &
}
took() { out=$(<"$TMP/$1.out"); rc=$(<"$TMP/$1.rc"); cp "$TMP/$1.calls" "$TMP/docker.log"; }
start all STUB_HANG=all
start compose STUB_HANG=compose
start inspect STUB_HANG=inspect
# nothing hangs here: a limit that no call of a busy machine reaches
start psfail STUB_PS_FAIL=1 DOCKER_CALL_TIMEOUT=30
wait
took all
check "hung: exit 1"           '[ "$rc" = 1 ]'
check "hung: NOT-CHECKED"      'grep -q "^NOT-CHECKED: Docker does not answer (no reply to .docker ps. within 5s)" <<<"$out"'
check "hung: asked only once"  '[ "$(wc -l < "$TMP/docker.log")" = 1 ]'
check "hung: no table, nothing claimed" '! grep -qE "^STATUS |unchanged|^Database role" <<<"$out"'
check "hung: says it stopped"  'grep -q "stopped here, the rest was not checked" <<<"$out"'
took compose
check "compose hangs later: exit 1, names the time limit" '[ "$rc" = 1 ] && grep -q "^NOT-CHECKED: Docker does not answer (no reply to .docker compose. within 5s)" <<<"$out"'
check "compose hangs later: not called a file that does not render" '! grep -q "does not render" <<<"$out"'
check "compose hangs later: the later files are not waited for" '[ "$(grep -c "^compose " "$TMP/docker.log")" = 1 ]'
# a call inside the lib loop that reads from <(first_owner_rows)
took inspect
check "a later inspect hangs: exit 1, said once" '[ "$rc" = 1 ] && [ "$(grep -c "does not answer" <<<"$out")" = 1 ]'
check "a later inspect hangs: one inspect, not one per check" '[ "$(grep -c "^inspect " "$TMP/docker.log")" = 1 ]'
took psfail
check "docker ps fails at once: the report goes on" '[ "$rc" = 1 ] && grep -q "^NOT-CHECKED: cannot list containers" <<<"$out" && grep -q "^Owner accounts" <<<"$out"'
mv "$TMP/docker.keep" "$TMP/bin/docker"

# A container made from another folder, and one whose image differs. It was made
# with hash made-hash; STUB_HERE is what the checkout's docker/ gives.
cat > "$TMP/bin/docker" <<STUB
#!/bin/sh
[ "\$1" != version ] || { echo 28.0.1; exit 0; }
[ "\$1 \$2" != "image inspect" ] || { [ -n "\$STUB_REF_ID" ] || exit 1; echo "\$STUB_REF_ID"; exit 0; }
[ "\$1 \$2 \$3" != "inspect --format {{.Image}}" ] || { echo sha256:run; exit 0; }
for a; do last=\$a; case "\$a" in */compose.*.yml) file=\${a##*/} ;; esac; done
case "\$*" in
  *"config --services"*) case "\$file" in compose.training.yml) echo label-studio ;; compose.inference.yml) echo vllm-embed ;; esac ;;
  *"config --format json"*) case "\$file" in
      compose.training.yml) echo '{"name":"ai-training","services":{"label-studio":{"container_name":"label-studio","image":"studio:1"}}}' ;;
      compose.inference.yml) echo '{"name":"ai-inference","services":{"vllm-embed":{"container_name":"vllm-embed","image":"vllm:1"}}}' ;;
      *) echo '{}' ;;
    esac ;;
  *"--project-directory $TMP/repo/docker -f "*"config --hash"*) [ -n "\$STUB_HERE" ] || exit 1; echo "\$last \$STUB_HERE" ;;
  *"config --hash"*) echo "\$last made-hash" ;;
  "ps -a --format"*) echo "\$STUB_SVC|\$STUB_PROJECT|\$STUB_SVC|\$STUB_WD|made-hash|running" ;;
esac
exit 0
STUB
mkdir -p "$TMP/elsewhere"
printf 'ZED=1\nMCP_A=1\nMCPB=\nOPTIONAL_KEY=\n' > "$TMP/repo/docker/.env"
# made SVC PROJECT [VAR=val...]: one run with --all; by default nothing differs
made() {
    local svc=$1 project=$2; shift 2
    out="$(env -u LC_ALL -u DISABLED_SERVICES PATH="$TMP/bin" STUB_SVC="$svc" STUB_PROJECT="$project" \
           STUB_WD="$TMP/repo/docker" STUB_HERE=made-hash STUB_REF_ID=sha256:run "$@" \
           bash "$TMP/repo/scripts/predeploy-check.sh" --all 2>&1)"; rc=$?
}
row() { grep -qE "^$1 +$2 " <<<"$out"; }
# The checks are strings that check() evals.
# shellcheck disable=SC2016
{
made label-studio ai-training
check "same folder, same image: unchanged"  '[ "$rc" = 0 ] && row unchanged label-studio && ! grep -qE "^(IMAGE|RECREATE) " <<<"$out"'
made label-studio ai-training STUB_WD="$TMP/elsewhere" STUB_HERE=other-hash
check "another folder, other hash here: RECREATE, says why" \
    'row RECREATE label-studio && grep -qF "made from another folder ($TMP/elsewhere), would be recreated from $TMP/repo/docker" <<<"$out"'
check "another folder: not called unchanged" '! row unchanged label-studio && [ "$rc" = 0 ]'
made label-studio ai-training STUB_WD="$TMP/elsewhere"
check "another folder, same hash here: unchanged" 'row unchanged label-studio && ! grep -q "another folder" <<<"$out"'
made label-studio ai-training STUB_WD="$TMP/elsewhere" STUB_HERE=
check "no hash from this checkout: NOT-CHECKED, exit 1" '[ "$rc" = 1 ] && row NOT-CHECKED label-studio'
made vllm-embed ai-inference STUB_WD="$TMP/elsewhere" STUB_HERE=other-hash
check "vLLM made from another folder: exit 1" '[ "$rc" = 1 ] && grep -qE "^RECREATE +vllm-embed .*another folder.*vLLM would restart" <<<"$out"'
made label-studio ai-training STUB_REF_ID=sha256:new
check "image differs: IMAGE, not unchanged" \
    '[ "$rc" = 0 ] && row IMAGE label-studio && grep -qF "image differs: not the one studio:1 names on this host" <<<"$out" && ! row unchanged label-studio'
made vllm-embed ai-inference STUB_REF_ID=sha256:new
check "vLLM image differs: exit 1" '[ "$rc" = 1 ] && grep -qE "^IMAGE +vllm-embed .*image differs.*vLLM would restart" <<<"$out"'
made vllm-embed ai-inference STUB_REF_ID=
check "image not on this host: said, not claimed, exit 0" \
    '[ "$rc" = 0 ] && grep -qE "^IMAGE +vllm-embed .*image not compared" <<<"$out" && ! grep -qE "image differs|would restart" <<<"$out"'
}

out="$(PATH="$TMP/bin" bash "$TMP/repo/scripts/predeploy-check.sh" --help 2>&1)"
check "--help: the whole header" 'grep -q "also list unchanged containers" <<<"$out" && ! grep -q "set -euo" <<<"$out"'

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
