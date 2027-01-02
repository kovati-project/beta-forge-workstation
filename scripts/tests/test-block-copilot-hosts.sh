#!/usr/bin/env bash
# block-copilot-hosts.sh, against a hosts file in a temp directory. getent and resolvectl are
# stubs. --apply and --remove need root: run as root, in a user namespace or with sudo -n.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SCRIPT="$ROOT/scripts/block-copilot-hosts.sh"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
pass=0 fail=0
check() {  # description, command...
  if eval "$2"; then echo "  ok   $1"; pass=$((pass+1)); else echo "  FAIL $1"; fail=$((fail+1)); fi
}

mkdir "$WORK/bin"
printf '#!/bin/sh\nexit 0\n' > "$WORK/bin/resolvectl"
# Answers from the hosts file under test; any other name resolves to a public address.
cat > "$WORK/bin/getent" <<'STUB'
#!/bin/sh
[ "$2" != default.exp-tas.com ] || [ -n "$(awk -v h="$2" '$2==h' "$HOSTS_FILE")" ] || exit 2
a=$(awk -v h="$2" '$2==h{print $1; exit}' "$HOSTS_FILE")
echo "${a:-203.0.113.7} STREAM $2"
STUB
chmod +x "$WORK/bin/"*
export PATH="$WORK/bin:$PATH" HOSTS_FILE="$WORK/hosts"
printf '127.0.0.1 localhost\n' > "$HOSTS_FILE"
cp "$HOSTS_FILE" "$WORK/original"

out="$(bash "$SCRIPT")"
check "no option: prints the block"            'grep -q "^0.0.0.0 api.githubcopilot.com$" <<<"$out"'
check "no option: changes nothing"             'cmp -s "$HOSTS_FILE" "$WORK/original"'
check "no option: no CDN hosts"                '! grep -q "main.vscode-cdn.net" <<<"$out"'
out="$(bash "$SCRIPT" --with-cdn --no-telemetry)"
check "--with-cdn adds the CDN hosts"          'grep -q "main.vscode-cdn.net" <<<"$out"'
check "--no-telemetry leaves telemetry out"    '! grep -q "events.data.microsoft.com" <<<"$out"'
bash "$SCRIPT" --nonsense >/dev/null 2>&1
check "unknown option: exits 2"                '[[ $? -eq 2 ]]'
bash "$SCRIPT" --check >/dev/null 2>&1
check "--check without the block: exits 1"     '[[ $? -eq 1 ]]'
out="$(bash "$SCRIPT" --check)"
check "--check goes on past a name that does not resolve" 'grep -q "no DNS name  default.exp-tas.com" <<<"$out" && grep -q "not blocked$" <<<"$out"'

if [[ $EUID -eq 0 ]]; then as_root=()
elif unshare -r true 2>/dev/null; then as_root=(unshare -r)
elif sudo -n true 2>/dev/null; then as_root=(sudo -n env "PATH=$PATH" "HOSTS_FILE=$HOSTS_FILE")
else as_root=(none)
fi
if [[ ${as_root[0]-} == none ]]; then
  echo "  skipped: --apply and --remove need root, and there is no way to get it here"
else
  [[ $EUID -ne 0 ]] && { bash "$SCRIPT" --apply >/dev/null 2>&1
    check "--apply without root: refused, unchanged" '[[ $? -eq 1 ]] && cmp -s "$HOSTS_FILE" "$WORK/original"'; }
  "${as_root[@]}" bash "$SCRIPT" --apply >/dev/null
  "${as_root[@]}" bash "$SCRIPT" --apply >/dev/null
  check "--apply twice: one block"             '[[ $(grep -c "^# >>> block-copilot-hosts" "$HOSTS_FILE") -eq 1 ]]'
  check "--apply keeps the existing lines"     'grep -q "^127.0.0.1 localhost$" "$HOSTS_FILE"'
  bash "$SCRIPT" --check >/dev/null
  check "--check with the block: exits 0"      '[[ $? -eq 0 ]]'
  "${as_root[@]}" bash "$SCRIPT" --remove >/dev/null
  check "--remove restores the file"           'cmp -s "$HOSTS_FILE" "$WORK/original"'
  printf '%s\n' '127.0.0.1 localhost' '# >>> block-copilot-hosts (managed by beta-workstation/scripts/block-copilot-hosts.sh) >>>' '10.0.0.1 keep-me' > "$HOSTS_FILE"
  cp "$HOSTS_FILE" "$WORK/damaged"
  for flag in --apply --remove; do
    "${as_root[@]}" bash "$SCRIPT" "$flag" >/dev/null 2>&1
    check "$flag with no END line: refused, unchanged" '[[ $? -eq 1 ]] && cmp -s "$HOSTS_FILE" "$WORK/damaged"'
  done
fi
echo "passed: $pass  failed: $fail"
[[ $fail -eq 0 ]]
