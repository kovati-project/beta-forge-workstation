#!/usr/bin/env bash
# Block GitHub Copilot's network endpoints (and, by default, the Microsoft
# telemetry/experiment hosts it reports to) on this client by pointing them at
# 0.0.0.0 / :: in /etc/hosts. Local models via vllm-copilot and Continue keep
# working: they talk to your own model server.
#
# Usage: sudo bash scripts/block-copilot-hosts.sh [--apply|--remove|--check] [options]
#
#   (no action)       dry run: print the block that would be written
#   --apply           write/replace the marked block in /etc/hosts (backs it up first)
#   --remove          delete the marked block
#   --check           resolve every listed host and report blocked / NOT blocked
#   --no-telemetry    leave the Microsoft telemetry + experiment hosts alone
#   --with-cdn        also block the CDN hosts Copilot fetches from (see below)
#
# Host list comes from the built-in Copilot extension shipped with VS Code
# 1.147 (/usr/share/code/resources/app/extensions/copilot/dist/extension.js,
# Copilot Chat 0.75.0), checked 2026-11-28:
#   - Hardcoded: api.githubcopilot.com, api-model-lab, exp.{individual,
#     business,enterprise}, copilot-proxy/-telemetry/origin-tracker
#     .githubusercontent.com, plus the Microsoft telemetry/ExP hosts.
#   - Runtime: once signed in, Copilot fetches a token from
#     api.github.com/copilot_internal/v2/token whose `endpoints` field
#     (api, proxy, telemetry, origin-tracker, exp) overrides the defaults. Those
#     are the *.{individual,business,enterprise}.githubcopilot.com names below.
#     A new name there gets past this list; /etc/hosts has no wildcards. For a
#     wildcard block of *.githubcopilot.com use a DNS filter (dnsmasq, Pi-hole).
#
# NOT blocked, on purpose: github.com and api.github.com (git, the GitHub PR
# extension and sign-in use them). While VS Code is signed in to Copilot, the
# token request to api.github.com still goes out. To stop it, take Copilot's
# access away: Accounts menu > your GitHub account > Manage Trusted Extensions,
# untick GitHub Copilot Chat (or sign out of Copilot).
#
# --with-cdn hosts: main.vscode-cdn.net (BYOK known-model list; a failed fetch
# is caught and logged), embeddings.vscode-cdn.net (tool-embedding cache) and
# openaipublic.blob.core.windows.net (tokenizers; o200k/cl100k ship bundled in
# dist/). Opt-in because VS Code core may use vscode-cdn.net too.
#
# Restart VS Code after --apply or --remove: Electron caches DNS answers.
set -euo pipefail

HOSTS_FILE="${HOSTS_FILE:-/etc/hosts}"
BEGIN="# >>> block-copilot-hosts (managed by beta-workstation/scripts/block-copilot-hosts.sh) >>>"
END="# <<< block-copilot-hosts <<<"

COPILOT_HOSTS=(
  # hardcoded in extension.js
  api.githubcopilot.com
  api-model-lab.githubcopilot.com
  exp.individual.githubcopilot.com
  exp.business.githubcopilot.com
  exp.enterprise.githubcopilot.com
  copilot-proxy.githubusercontent.com
  copilot-telemetry.githubusercontent.com
  origin-tracker.githubusercontent.com
  # handed out at runtime in the token's `endpoints` field
  api.individual.githubcopilot.com
  api.business.githubcopilot.com
  api.enterprise.githubcopilot.com
  proxy.individual.githubcopilot.com
  proxy.business.githubcopilot.com
  proxy.enterprise.githubcopilot.com
  telemetry.individual.githubcopilot.com
  telemetry.business.githubcopilot.com
  telemetry.enterprise.githubcopilot.com
  origin-tracker.individual.githubcopilot.com
  origin-tracker.business.githubcopilot.com
  origin-tracker.enterprise.githubcopilot.com
)

TELEMETRY_HOSTS=(
  mobile.events.data.microsoft.com
  browser.events.data.microsoft.com
  dc.services.visualstudio.com
  dc-int.services.visualstudio.com
  rt.services.visualstudio.com
  westus-0.in.applicationinsights.azure.com
  westeurope-5.in.applicationinsights.azure.com
  breeze.aimon.applicationinsights.io
  js.monitor.azure.com
  az416426.vo.msecnd.net
  default.exp-tas.com
)

CDN_HOSTS=(
  main.vscode-cdn.net
  embeddings.vscode-cdn.net
  openaipublic.blob.core.windows.net
)

action=dry-run telemetry=1 cdn=0
for arg in "$@"; do
  case "$arg" in
    --apply)        action=apply ;;
    --remove)       action=remove ;;
    --check)        action=check ;;
    --no-telemetry) telemetry=0 ;;
    --with-cdn)     cdn=1 ;;
    -h|--help)      awk 'NR>1 && !/^#/ {exit} NR>1 {sub(/^# ?/, ""); print}' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

hosts=("${COPILOT_HOSTS[@]}")
(( telemetry )) && hosts+=("${TELEMETRY_HOSTS[@]}")
(( cdn )) && hosts+=("${CDN_HOSTS[@]}")

render_block() {
  echo "$BEGIN"
  echo "# written $(date -Iseconds); remove with: sudo bash $0 --remove"
  for h in "${hosts[@]}"; do
    printf '0.0.0.0 %s\n:: %s\n' "$h" "$h"
  done
  echo "$END"
}

# /etc/hosts without our block (prints the whole file if there is none).
strip_block() {
  awk -v b="$BEGIN" -v e="$END" '$0==b{skip=1; next} $0==e{skip=0; next} !skip' "$HOSTS_FILE"
}

need_root() {
  [[ $EUID -eq 0 ]] || { echo "needs root: sudo bash $0 $*" >&2; exit 1; }
}

# A BEGIN line with no END line would make strip_block drop the rest of the file.
check_markers() {
  awk -v b="$BEGIN" -v e="$END" '$0==b{if(open) bad=1; open=1; next} $0==e{if(!open) bad=1; open=0} END{exit (bad||open)}' \
    "$HOSTS_FILE" || { echo "the block-copilot-hosts marker lines in $HOSTS_FILE are damaged; fix them by hand, nothing was changed" >&2; exit 1; }
}

write_hosts() {  # $1 = new content file; overwrite in place so the inode/perms stay
  local backup
  backup="$HOSTS_FILE.bak-copilot-$(date +%Y%m%d-%H%M%S)"
  cp -p "$HOSTS_FILE" "$backup"
  echo "backup: $backup"
  cat "$1" > "$HOSTS_FILE"
  if command -v resolvectl >/dev/null; then resolvectl flush-caches 2>/dev/null || true; fi
  echo "Restart VS Code so it drops cached DNS answers."
}

check() {
  local blocked=0 open=0 addr
  for h in "${hosts[@]}"; do
    addr="$(getent ahosts "$h" 2>/dev/null | awk 'NR==1{print $1}')" || true
    if [[ -z "$addr" ]]; then
      printf '  no DNS name  %s\n' "$h"; blocked=$((blocked+1))
    elif [[ "$addr" == "0.0.0.0" || "$addr" == "::" ]]; then
      printf '  blocked      %s\n' "$h"; blocked=$((blocked+1))
    else
      printf '  NOT blocked  %s -> %s\n' "$h" "$addr"; open=$((open+1))
    fi
  done
  echo "$blocked blocked, $open not blocked"
  (( open == 0 ))
}

case "$action" in
  dry-run)
    echo "Dry run. Would write this block to $HOSTS_FILE (re-run with --apply):"
    echo
    render_block
    ;;
  apply)
    need_root --apply
    check_markers
    tmp="$(mktemp)"; trap 'rm -f "$tmp"' EXIT
    { strip_block; render_block; } > "$tmp"
    write_hosts "$tmp"
    echo "Blocked ${#hosts[@]} hosts."
    check || true
    ;;
  remove)
    need_root --remove
    check_markers
    grep -qxF "$BEGIN" "$HOSTS_FILE" || { echo "no block-copilot-hosts block in $HOSTS_FILE"; exit 0; }
    tmp="$(mktemp)"; trap 'rm -f "$tmp"' EXIT
    strip_block > "$tmp"
    write_hosts "$tmp"
    echo "Block removed."
    ;;
  check)
    check
    ;;
esac
