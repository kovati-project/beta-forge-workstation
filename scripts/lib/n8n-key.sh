#!/usr/bin/env bash
# Shared helper: retire a stale N8N_ENCRYPTION_KEY line in docker/.env WITHOUT
# deleting n8n's own key file (#134).
#
# n8n keeps the key that encrypts every stored credential in
# /data/n8n/config ({"encryptionKey": "..."}). docker/.env no longer carries
# the key (compose.agentic.yml does not pass it), so a leftover line there is
# only noise. start-all.sh and update.sh used to drop that line and then
# `rm -f /data/n8n/config`, which throws away the only copy of the key that
# the credentials in the n8n database were encrypted with.
#
# This function never touches the config file. It only removes the .env line,
# and only when the config file holds a key (so the key is not lost):
#   config key present, same as the env value  -> line removed
#   config key present, different from the env -> line removed, loudly: n8n
#       itself refuses a mismatch, and the config file is what it created
#       first, so it is the one the credentials use. The old value is kept in
#       the .env backup.
#   config missing, unreadable or without a key -> line KEPT: the env value
#       may be the only copy of the key.
#   the line cannot be removed on its own (env_file_can_edit) -> KEPT, with the
#       reason: e.g. it assigns a second key too, which would go with it.
#   another line assigns it in a form that is not removed (`KEY: value`, a second
#       assignment on a line) -> KEPT: compose would read that one instead.
# Whenever the line is removed, docker/.env is first copied to
# docker/.env.bak-<timestamp> (mode 600).
#
# The rewrite goes through env_file_write (lib/env-file.sh).
#
# Env: N8N_CONFIG_FILE (default /data/n8n/config)
# Usage: source "$REPO_ROOT/scripts/lib/n8n-key.sh"
#        n8n_retire_env_key "$REPO_ROOT/docker/.env"
# Prints notices on stdout/stderr. Returns
#   0  done, or the line was left on purpose (the reasons above)
#   1  docker/.env is incomplete (a write of it did not finish, this one or an earlier one,
#      env_file_complete): the caller must start nothing from it
#   2  no file could be created next to docker/.env: the line is left, the file unchanged

# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_value

n8n_retire_env_key() {
    local env_file="$1" cfg="${N8N_CONFIG_FILE:-/data/n8n/config}"
    local env_key cfg_key backup assigns
    assigns=$(env_file_key_pattern N8N_ENCRYPTION_KEY)

    env_file_complete "$env_file" || return 1
    env_file_assigns "$env_file" N8N_ENCRYPTION_KEY || return 0

    if ! env_key=$(env_file_value "$env_file" N8N_ENCRYPTION_KEY); then
        echo "[!] Leaving N8N_ENCRYPTION_KEY in $env_file." >&2
        return 0
    fi

    cfg_key=""
    if [[ -r "$cfg" ]]; then
        cfg_key=$(sed -n 's/.*"encryptionKey"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$cfg" | head -n1)
    fi

    if [[ -z "$cfg_key" ]]; then
        echo "[!] N8N_ENCRYPTION_KEY is in $env_file but $cfg is missing, unreadable or has no key." >&2
        echo "    Keeping the .env line (it may be the only copy of the key) and NOT touching $cfg." >&2
        return 0
    fi

    if ! env_file_can_edit "$env_file" N8N_ENCRYPTION_KEY; then
        echo "[!] Leaving N8N_ENCRYPTION_KEY in $env_file (n8n keeps using the key in $cfg)." >&2
        return 0
    fi

    local tmp new
    # next to docker/.env, not in /tmp: it holds the other secrets
    if ! tmp=$(umask 077; mktemp "$env_file.bak-n8n-XXXXXX"); then
        echo "[!] Could not create a file next to $env_file (is its directory writable? disk full?)." >&2
        echo "    N8N_ENCRYPTION_KEY was not removed; $env_file is unchanged." >&2
        return 2
    fi
    if ! LC_ALL=C sed -E "$(env_file_sed_skip "$env_file")/$assigns/d" "$env_file" > "$tmp"; then
        rm -f "$tmp"
        echo "[!] Could not rewrite $env_file; leaving N8N_ENCRYPTION_KEY in place." >&2
        return 0
    fi
    # not grep -q: it would stop reading early, a failed pipe under pipefail
    if env_file_names "$tmp" | grep -x N8N_ENCRYPTION_KEY >/dev/null; then
        rm -f "$tmp"
        echo "[!] Leaving N8N_ENCRYPTION_KEY in $env_file (n8n keeps using the key in $cfg):" >&2
        echo "    another line assigns it too (\`KEY: value\`, or after another value on the line)," >&2
        echo "    which compose would then read. Remove both by hand." >&2
        return 0
    fi

    backup="$env_file.bak-$(date +%Y%m%d-%H%M%S)"
    if ! ( umask 077; cp -p "$env_file" "$backup" && chmod 600 "$backup" ) 2>/dev/null; then
        rm -f "$tmp"
        echo "[!] Could not back up $env_file; leaving N8N_ENCRYPTION_KEY in place." >&2
        return 0
    fi
    local ENV_FILE_DAMAGED=""
    if ! { new="$(cat "$tmp" && printf x)" && env_file_write "$env_file" "${new%x}"; }; then
        rm -f "$tmp"
        echo "[!] Could not rewrite $env_file (backup: $backup)." >&2
        [[ -z "$ENV_FILE_DAMAGED" ]] || return 1
        return 0
    fi
    rm -f "$tmp"

    if [[ "$cfg_key" == "$env_key" ]]; then
        echo "Removed N8N_ENCRYPTION_KEY from $env_file (n8n keeps the same key in $cfg; backup: $backup)"
    else
        echo "[!] Removed N8N_ENCRYPTION_KEY from $env_file, but it DIFFERS from the key in $cfg." >&2
        echo "    n8n keeps using the key in $cfg (untouched). The old value is in $backup." >&2
        echo "    If saved credentials fail to decrypt, they were made with the old value." >&2
    fi
    return 0
}
