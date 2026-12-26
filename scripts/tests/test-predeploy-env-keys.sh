#!/usr/bin/env bash
# The "Keys in docker/.env.example missing" section of scripts/predeploy-check.sh.
# Runs the real script from a scratch copy of the repo layout with a stub `docker`
# (no containers) and a stub `sort` whose order differs from comm's unless LC_ALL=C.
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
printf '#!/bin/sh\n[ "$1" = compose ] && echo "{}"\nexit 0\n' > "$TMP/bin/docker"
real_sort="$(command -v sort)"
cat > "$TMP/bin/sort" <<EOF
#!/bin/sh
[ "\${LC_ALL:-}" = C ] && exec "$real_sort" "\$@"
exec "$real_sort" -r "\$@"
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/sort"
run() { out="$(env -u LC_ALL PATH="$TMP/bin:$PATH" bash "$TMP/repo/scripts/predeploy-check.sh" 2>&1)"; rc=$?; }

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
check "owners: nothing runs, all skipped" '[ "$(grep -c "^  skipped .*: not running" <<<"$out")" = 4 ]'
cp "$TMP/bin/docker" "$TMP/docker.keep"
printf '#!/bin/sh\n[ "$1" = compose ] && echo "{}"\n[ "$1" = inspect ] && [ "$2" = -f ] && [ "$3" = "{{.State.Running}}" ] && echo true\nexit 0\n' > "$TMP/bin/docker"
cat > "$TMP/bin/curl" <<'EOF'
#!/bin/sh
for u; do :; done
case "$u" in
  */schedule)      printf 200 ;;
  */rest/settings) printf '{"showSetupOnFirstLoad":true}\n200' ;;
  */api/config)    printf '{"status":true}\n200' ;;
  *)               printf '\n503' ;;
esac
EOF
chmod +x "$TMP/bin/curl"
run
check "owners: exit status unchanged"  '[ "$rc" = 0 ]'
check "owners: unclaimed app is OPEN"  'grep -q "^  OPEN  *n8n: has no owner" <<<"$out"'
check "owners: open API is OPEN"       'grep -q "^  OPEN  *Loadout Manager API: answers without a key" <<<"$out"'
check "owners: claimed app is ok"      'grep -q "^  ok  *Open WebUI: has an owner" <<<"$out"'
check "owners: 503 is unknown"         'grep -q "^  unknown  *Dify: cannot tell.*HTTP 503" <<<"$out"'
check "owners: names the runbook"      'grep -q "fix: docs/troubleshooting-runbook.md" <<<"$out"'
printf '#!/bin/sh\ncase "$*" in *schedule) ;; *) echo ;; esac\nprintf 000\nexit 7\n' > "$TMP/bin/curl"
run
check "owners: unreachable apps do not end the list" '[ "$rc" = 0 ] && [ "$(grep -c "^  unknown .*: cannot tell.*HTTP 000" <<<"$out")" = 4 ]'
mv "$TMP/docker.keep" "$TMP/bin/docker"; rm "$TMP/bin/curl"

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
case "\$*" in
  *"config --services"*) case "\$*" in *compose.training.yml*) echo label-studio ;; esac ;;
  *"config --format json"*) case "\$*" in *compose.training.yml*) echo '{"name":"ai-training"}' ;; *) echo '{}' ;; esac ;;
  *"config --hash"*) echo "label-studio new-hash" ;;
  "ps -a --format"*) echo "label-studio|\${STUB_PROJECT:-ai-training}|label-studio|$TMP/repo/docker|old-hash|\${STUB_STATE:-exited}" ;;
esac
exit 0
STUB
ls_run() { out="$(env -u LC_ALL -u DISABLED_SERVICES PATH="$TMP/bin:$PATH" bash "$TMP/repo/scripts/predeploy-check.sh" "$@" 2>&1)"; rc=$?; }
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

out="$(PATH="$TMP/bin:$PATH" bash "$TMP/repo/scripts/predeploy-check.sh" --help 2>&1)"
check "--help: the whole header" 'grep -q "also list unchanged containers" <<<"$out" && ! grep -q "set -euo" <<<"$out"'

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
