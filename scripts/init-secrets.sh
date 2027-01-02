#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Generate secrets for a fresh deployment.
# Run once on the workstation BEFORE deploy-all.sh.
#
# Usage:
#   bash scripts/init-secrets.sh                       full run (generate + render)
#   bash scripts/init-secrets.sh --force               also overwrite an existing
#                                                      configs/postgres/init.sql
#   bash scripts/init-secrets.sh --render-postgres-init
#                                                      only render init.sql from
#                                                      docker/.env (no new secrets)
#   bash scripts/init-secrets.sh --ensure-webhook-token
#                                                      only add ALERTMANAGER_WEBHOOK_TOKEN
#                                                      to an existing docker/.env if it is
#                                                      missing or empty (nothing else is
#                                                      touched); then recreate alertmanager
#   bash scripts/init-secrets.sh --ensure-langfuse-salt
#                                                      only add LANGFUSE_SALT (Langfuse's SALT)
#                                                      to an existing docker/.env if it is
#                                                      missing or empty; never rotates one
#   bash scripts/init-secrets.sh --ensure-mcp-token    only add MCP_AUTH_TOKEN and the per-server
#                                                      MCP_{FILESYSTEM,BROWSER,CODE_EXEC,FETCH}_TOKEN
#                                                      (#215) to an existing docker/.env where
#                                                      missing or empty; never rotates one
#   bash scripts/init-secrets.sh --ensure-dify-keys    only add DIFY_INNER_API_KEY,
#                                                      DIFY_PLUGIN_DAEMON_KEY,
#                                                      DIFY_SANDBOX_API_KEY,
#                                                      DIFY_REDIS_PASSWORD and
#                                                      DIFY_INIT_PASSWORD to an existing
#                                                      docker/.env if missing (#244, #290,
#                                                      #329); also
#                                                      done (warn-only) by --ensure-mcp-token
#   bash scripts/init-secrets.sh --ensure-jupyter-token
#                                                      only add JUPYTER_TOKEN to an existing
#                                                      docker/.env if it is missing or empty
#                                                      (compose.training.yml no longer has a
#                                                      default); changes nothing else
#   bash scripts/init-secrets.sh --ensure-webui-admin  only add WEBUI_ADMIN_PASSWORD to an existing
#                                                      docker/.env if it is missing or empty: the
#                                                      password of the Open WebUI admin account the
#                                                      container creates at start while no user
#                                                      exists (#245); never rotates, changes
#                                                      nothing else
#   bash scripts/init-secrets.sh --ensure-overseer-token
#                                                      only add OVERSEER_API_TOKEN (the bearer
#                                                      token of the OpenHands overseer API,
#                                                      docs/runbooks/openhands-overseer.md) to an
#                                                      existing docker/.env if it is missing or
#                                                      empty; never rotates one, never prints it.
#                                                      The overseer is opt-in: a full run does not
#                                                      generate this token, and deploy-phase11.sh
#                                                      starts the overseer only when it is set
#   bash scripts/init-secrets.sh --ensure-sso-keys=APP only add the single sign-on keys of APP
#                                                      (grafana, langfuse or open-webui) where
#                                                      missing or empty: client ID and secret,
#                                                      for open-webui its other WEBUI_OIDC_*
#                                                      settings too. scripts/setup-sso.sh runs
#                                                      it and gives Authentik the same values;
#                                                      a full run does not make them
#   bash scripts/init-secrets.sh --rotate-sso-secret=APP
#                                                      only replace that app's client secret;
#                                                      used by scripts/setup-sso.sh --rotate,
#                                                      which also tells Authentik
#   bash scripts/init-secrets.sh --sync-db-role-passwords
#                                                      set the Postgres app roles (langfuse, n8n,
#                                                      dify; dify-db's dify) that do not accept the
#                                                      password in docker/.env to that password
#                                                      (#475). Saves their old hashes first, to
#                                                      docker/postgres-roles.bak-*.sql (mode 600).
#                                                      Changes running databases; docker/.env and
#                                                      containers are left alone
#
# The --ensure-* modes and --render-postgres-init edit whole lines of docker/.env, and
# hold back nothing compose would start with. For a key that compose reads no value for,
# they rewrite its KEY= lines or append one; where a rewrite would lose or change something
# else (the line assigns a second key or starts a value over several lines, or compose
# takes the key from a second assignment or a `KEY: value` line) they only append a new
# last line, which compose takes over the earlier one. A value compose already reads from
# such a place is left alone, with a warning; --ensure-webhook-token appends a new one
# there, since loadout-manager does not read it either. A KEY= line with a value is kept
# unless a later assignment the scripts do not read (`KEY: ""`, `A=1 KEY=`) leaves compose
# with an empty one; it is not judged by what a `$` in it expands to. Exit 4, nothing
# written: a quote is never closed, so compose cannot read the file (env_file_can_edit,
# lib/env-file.sh).
#
# Every write of docker/.env, the full run's too, first puts the whole new content next to
# it (docker/.env.bak-write-*, mode 600), then copies that over docker/.env (same inode). If
# the copy fails (disk full), that file is kept and the command to restore it is printed
# (env_file_write, lib/env-file.sh). While it is there and differs from docker/.env, the
# full run, the --ensure-* modes, --render-postgres-init, --sync-db-role-passwords and the
# scripts that start stacks refuse and say how to restore it (env_file_complete).
#
# Writes:  docker/.env          (loaded automatically by all compose files; mode 600
#                                  from the start: it is created with umask 077)
#          configs/postgres/init.sql  (rendered from init.sql.template; gitignored,
#                                      mode 600 — SQL needs literal values)
#          configs/searxng/settings.yml  (rendered from settings.yml.template; not a compose env var)
#   bash scripts/init-secrets.sh --render-searxng     only re-render settings.yml (keeps its
#                                                      key; picks up WORKSTATION_HOST)
#
# Re-running over an existing docker/.env (answer "y" at the prompt):
#   - the old file is first copied to docker/.env.bak-<timestamp> (mode 600,
#     gitignored); it is the only record of the old generated secrets
#   - keys this script does not generate (AUTHENTIK_TOKEN, HUGGINGFACE_TOKEN,
#     VLLM_TAG, LOADOUT_API_KEY, anything you added) are carried over unchanged
#     (a quoted value over several lines too). With a quote that is never closed, or
#     a line holding two assignments (`A="x" B=y`), nothing is written. Not carried:
#     `KEY: value` lines and names with a dot or dash, which compose reads; they stay
#     in the backup
#   - a blank GitHub username and PAT keep the old GHCR_USER / GHCR_TOKEN; with only
#     one of the two answered, it asks again
#
# configs/postgres/init.sql is NEVER committed. The tracked source of truth is
# configs/postgres/init.sql.template, which holds @..._DB_PASSWORD@ placeholders.
# Rendering is idempotent: an init.sql that already holds real values is left
# alone unless --force is given. NOTE: Postgres only executes init.sql when its
# data directory is first created, so re-rendering does NOT change the passwords
# of an already-initialised volume — see docs/runbooks/rotate-postgres-passwords.md.
#
# Re-sync safe: compose files always use ${VAR} references; docker/.env is
# excluded from sync so secrets survive rsync updates.

set -euo pipefail

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

log()  { echo -e "${GREEN}[✓]${NC} $*"; }
warn() { echo -e "${YELLOW}[!]${NC} $*"; }
err()  { echo -e "${RED}[✗]${NC} $*" >&2; }

ENV_FILE="docker/.env"
ENV_FILE_DAMAGED=""   # set by env_file_write when a write left ENV_FILE incomplete

# WORKSTATION_HOST: exported env, else docker/.env, else 10.10.10.2 (#51)
# shellcheck source=lib/workstation-host.sh
source "$REPO_ROOT/scripts/lib/workstation-host.sh"
# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"   # env_file_value
cd "$REPO_ROOT"   # after env-file.sh, which notes whether the caller passed OLDPWD

# ── Arguments ─────────────────────────────────────────────────────────────────
FORCE=0
RENDER_ONLY=0
RENDER_SEARXNG=0
ENSURE_WEBHOOK=0
ENSURE_LANGFUSE_SALT=0
ENSURE_MCP_TOKEN=0
ENSURE_JUPYTER_TOKEN=0
ENSURE_DIFY_KEYS=0
ENSURE_WEBUI_ADMIN=0
ENSURE_OVERSEER_TOKEN=0
ENSURE_SSO=""
ENSURE_VALUE=""
ROTATE_SSO=""
SYNC_DB_ROLES=0
for arg in "$@"; do
    case "$arg" in
        --force)                FORCE=1 ;;
        --render-postgres-init) RENDER_ONLY=1 ;;
        --render-searxng)       RENDER_SEARXNG=1 ;;
        --ensure-webhook-token) ENSURE_WEBHOOK=1 ;;
        --ensure-langfuse-salt) ENSURE_LANGFUSE_SALT=1 ;;
        --ensure-mcp-token)     ENSURE_MCP_TOKEN=1 ;;
        --ensure-jupyter-token) ENSURE_JUPYTER_TOKEN=1 ;;
        --ensure-dify-keys)     ENSURE_DIFY_KEYS=1 ;;
        --ensure-webui-admin)   ENSURE_WEBUI_ADMIN=1 ;;
        --ensure-overseer-token) ENSURE_OVERSEER_TOKEN=1 ;;
        --ensure-sso-keys=grafana|--ensure-sso-keys=langfuse|--ensure-sso-keys=open-webui)
                                ENSURE_SSO=${arg#*=} ;;
        --rotate-sso-secret=grafana|--rotate-sso-secret=langfuse|--rotate-sso-secret=open-webui)
                                ROTATE_SSO=${arg#*=} ;;
        --sync-db-role-passwords) SYNC_DB_ROLES=1 ;;
        -h|--help)
            sed -n '2,/^$/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *) err "Unknown argument: $arg (try --help)"; exit 2 ;;
    esac
done

# ── Render configs/postgres/init.sql from its template ───────────────────────
# Uses LANGFUSE_DB_PASSWORD / N8N_DB_PASSWORD / DIFY_DB_PASSWORD from the
# environment (full run) or from docker/.env (--render-postgres-init).
# The same variables feed compose: Langfuse's DATABASE_URL uses
# LANGFUSE_DB_PASSWORD and Dify uses DIFY_DB_PASSWORD, so the SQL and the
# service connection strings cannot drift apart.
# File mode defaults to 600 (at rest). The postgres image reads init.sql as its
# in-container "postgres" user, which cannot open a 600 file owned by the host
# user, so scripts/deploy-phase09.sh relaxes it to 644 only for the first
# initialisation of the data volume and then restores 600. If you start the
# stack some other way on a FRESH volume, render with INIT_SQL_MODE=644.
PG_INIT_TEMPLATE="configs/postgres/init.sql.template"
PG_INIT_OUT="configs/postgres/init.sql"

# True if the file still carries template placeholders or the legacy values
# that scripts/reset-secrets.sh writes (i.e. it holds no real passwords yet).
pg_init_unrendered() {
    grep -qE "@(LANGFUSE|N8N|DIFY)_DB_PASSWORD@|PASSWORD '(langfuse|n8n|dify)_pass'" "$1"
}

# Print the value of KEY from a dotenv-style file without executing it.
read_env_value() { env_file_value "$@"; }

render_postgres_init() {
    local mode="${INIT_SQL_MODE:-600}"

    # Docker makes a root-owned directory when it bind-mounts a path that does
    # not exist. mv would then drop the rendered file INSIDE it and report success.
    if [[ -d "$PG_INIT_OUT" ]]; then
        err "$PG_INIT_OUT is a directory (Docker created it for a bind mount of a missing file)."
        err "  fix: sudo rmdir $PG_INIT_OUT   (only removes an empty one), then"
        err "  bash scripts/init-secrets.sh --render-postgres-init"
        return 1
    fi

    if [[ ! -f "$PG_INIT_TEMPLATE" ]]; then
        if [[ -f "$PG_INIT_OUT" ]]; then
            warn "$PG_INIT_TEMPLATE missing — leaving existing $PG_INIT_OUT untouched"
            return 0
        fi
        err "$PG_INIT_TEMPLATE not found — cannot render $PG_INIT_OUT"
        return 1
    fi

    # Render-only (deploy-time) mode: never touch a file that already has values.
    if (( RENDER_ONLY )) && (( ! FORCE )) && [[ -f "$PG_INIT_OUT" ]] \
            && ! pg_init_unrendered "$PG_INIT_OUT"; then
        log "$PG_INIT_OUT already rendered — leaving as is"
        return 0
    fi

    if (( RENDER_ONLY )); then
        if [[ ! -f "$ENV_FILE" ]]; then
            err "$ENV_FILE not found — run: bash scripts/init-secrets.sh"
            return 1
        fi
        env_file_complete "$ENV_FILE" || return 1
        LANGFUSE_DB_PASSWORD=$(read_env_value "$ENV_FILE" LANGFUSE_DB_PASSWORD) || return 1
        DIFY_DB_PASSWORD=$(read_env_value "$ENV_FILE" DIFY_DB_PASSWORD) || return 1
        N8N_DB_PASSWORD=$(read_env_value "$ENV_FILE" N8N_DB_PASSWORD) || return 1
        if [[ -z "$LANGFUSE_DB_PASSWORD" || -z "$DIFY_DB_PASSWORD" ]]; then
            local key
            for key in LANGFUSE_DB_PASSWORD DIFY_DB_PASSWORD; do
                [[ -z "${!key}" ]] && env_file_compose "$ENV_FILE" "$key" || continue
                err "$key is set on line $ENV_FILE_LINE of $ENV_FILE, where this script does not read it - put it on its own KEY=value line (do not regenerate the secrets)"
                return 3
            done
            err "LANGFUSE_DB_PASSWORD / DIFY_DB_PASSWORD missing from $ENV_FILE — run: bash scripts/init-secrets.sh"
            return 1
        fi
        if [[ -z "$N8N_DB_PASSWORD" ]] && env_file_compose "$ENV_FILE" N8N_DB_PASSWORD \
                && [[ "$ENV_FILE_VALUE" =~ ^[A-Za-z0-9._~-]{16,}$ ]]; then
            N8N_DB_PASSWORD=$ENV_FILE_VALUE
            warn "N8N_DB_PASSWORD is set for compose on line $ENV_FILE_LINE of $ENV_FILE, but not on a KEY=value line of its own - used as it is, nothing written. Put it on its own line."
        elif [[ -z "$N8N_DB_PASSWORD" ]]; then
            # docker/.env generated before N8N_DB_PASSWORD existed, or with one only
            # compose reads that init.sql cannot take. n8n runs on SQLite and no compose
            # file passes this role password on: persist a fresh one, which compose
            # takes over an earlier line, so it is at least recoverable.
            [[ -z "$ENV_FILE_LINE" ]] \
                || warn "N8N_DB_PASSWORD on line $ENV_FILE_LINE of $ENV_FILE is not at least 16 chars of [A-Za-z0-9._~-] - the line is left as it is and a new password is added after it"
            write_mode N8N_DB_PASSWORD >/dev/null || return $?   # the line is appended either way
            N8N_DB_PASSWORD=$(openssl rand -hex 16)
            env_append "N8N_DB_PASSWORD=$N8N_DB_PASSWORD" || return 1
            warn "N8N_DB_PASSWORD was missing or not usable — generated and appended to $ENV_FILE"
        fi
    fi

    # Passwords end up in SQL string literals and in postgresql:// URLs, so only
    # URL-safe characters are accepted (generated values are hex).
    local name value
    for name in LANGFUSE_DB_PASSWORD N8N_DB_PASSWORD DIFY_DB_PASSWORD; do
        value="${!name:-}"
        if [[ ! "$value" =~ ^[A-Za-z0-9._~-]{16,}$ ]]; then
            err "$name must be at least 16 chars of [A-Za-z0-9._~-]"
            return 1
        fi
    done

    local content
    content="$(cat "$PG_INIT_TEMPLATE" && printf x)" \
        || { err "could not read $PG_INIT_TEMPLATE - not rendering"; return 1; }
    content="${content%x}"
    for name in LANGFUSE_DB_PASSWORD N8N_DB_PASSWORD DIFY_DB_PASSWORD; do
        if [[ "$content" != *"@${name}@"* ]]; then
            err "$PG_INIT_TEMPLATE has no @${name}@ placeholder"
            return 1
        fi
        value="${!name}"
        content="${content//@${name}@/$value}"
    done
    if [[ "$content" =~ @[A-Z0-9_]+_PASSWORD@ ]]; then
        err "$PG_INIT_TEMPLATE has an unknown placeholder — not rendering"
        return 1
    fi

    # Each step is checked: the full run calls this function with `||`, where set -e
    # does not stop it, and a full disk would leave a cut-short init.sql.
    local tmp
    tmp=$(umask 077; mktemp "$(dirname "$PG_INIT_OUT")/.init.sql.XXXXXX") \
        || { err "could not create a file in $(dirname "$PG_INIT_OUT") - $PG_INIT_OUT not written"; return 1; }
    if ! printf '%s' "$content" > "$tmp" || ! chmod "$mode" "$tmp"; then
        rm -f "$tmp"
        err "could not write $PG_INIT_OUT (is the disk full?) - an existing one is unchanged"
        return 1
    fi

    if [[ -f "$PG_INIT_OUT" ]]; then
        if cmp -s "$tmp" "$PG_INIT_OUT"; then
            rm -f "$tmp"
            chmod "$mode" "$PG_INIT_OUT" \
                || { err "could not set mode $mode on $PG_INIT_OUT"; return 1; }
            log "$PG_INIT_OUT already up to date"
            return 0
        fi
        if (( ! FORCE )) && ! pg_init_unrendered "$PG_INIT_OUT"; then
            rm -f "$tmp"
            warn "$PG_INIT_OUT exists with different passwords — NOT overwritten."
            warn "  docker/.env and init.sql are now out of sync. Re-run with --force to"
            warn "  re-render, and rotate live roles per docs/runbooks/rotate-postgres-passwords.md"
            return 0
        fi
    fi

    if ! mv -f "$tmp" "$PG_INIT_OUT"; then
        rm -f "$tmp"
        err "could not replace $PG_INIT_OUT - an existing one is unchanged"
        return 1
    fi
    log "$PG_INIT_OUT rendered from template (mode $mode)"
}

# ── Render configs/searxng/settings.yml from its template ────────────────────
# SearXNG's settings.yml has no env interpolation, so the key and the public
# base_url (from WORKSTATION_HOST) are rendered into an untracked file. An
# existing file's real key is kept unless --force (so a host's private key
# survives re-runs and `git pull`); base_url is re-rendered every time, so
# `--render-searxng` is also how a WORKSTATION_HOST change reaches SearXNG.
render_searxng_settings() {
    local tpl="configs/searxng/settings.yml.template" dst="configs/searxng/settings.yml"
    if [[ ! -f "$tpl" ]]; then
        warn "$tpl not found - skipping SearXNG settings"
        return 0
    fi
    if [[ -d "$dst" ]]; then
        err "$dst is a directory (Docker created it for a bind mount of a missing file)."
        err "  fix: sudo rmdir $dst   (only removes an empty one), then"
        err "  bash scripts/init-secrets.sh --render-searxng"
        return 1
    fi
    local secret=""
    if [[ -f "$dst" && $FORCE -eq 0 ]] && ! grep -qE '@SEARXNG_SECRET_KEY@|change-this-to-a-random-32-char-string' "$dst"; then
        secret="$(sed -n 's/^[[:space:]]*secret_key:[[:space:]]*"\{0,1\}\([^"]*\)"\{0,1\}[[:space:]]*$/\1/p' "$dst" | head -n 1)"
        [[ -n "$secret" ]] && log "$dst keeps its existing secret_key (use --force to regenerate)"
    fi
    [[ -n "$secret" ]] || secret="$(openssl rand -hex 16)"
    local tmp="$dst.tmp.$$"
    if ! sed -e "s|@SEARXNG_SECRET_KEY@|${secret}|" -e "s|@WORKSTATION_HOST@|${WORKSTATION_HOST}|" "$tpl" > "$tmp" 2>/dev/null \
       || ! mv -f "$tmp" "$dst" 2>/dev/null; then
        rm -f "$tmp" 2>/dev/null || true
        err "cannot write $dst - the directory is owned by the SearXNG container user."
        err "  fix: sudo chown \"\$USER\" configs/searxng   (re-chown to the container user afterwards)"
        return 1
    fi
    chmod 664 "$dst" 2>/dev/null || true
    log "$dst rendered from template (base_url host: ${WORKSTATION_HOST})"
}

# True if the host scripts read a value for KEY and compose is not given an empty one by a
# later assignment they do not read (`KEY=x`, then `KEY: ""` or `A=1 KEY=`). A value on the
# line compose does take is left as it is, whatever it expands to. Returns 2 if the value
# could not be read: the caller must then write nothing.
reader_value_holds() {
    local value
    value=$(read_env_value "$ENV_FILE" "$1") || { err "nothing written for $1"; return 2; }
    [[ -n "$value" ]] || return 1
    env_file_can_edit "$ENV_FILE" "$1" >/dev/null 2>&1 || true   # for ENV_FILE_UNREAD
    [[ -n "$ENV_FILE_UNREAD" ]] || return 0
    env_file_compose "$ENV_FILE" "$1"
}

# For a KEY without such a value: true, with a warning, if compose does read one for it
# (a second assignment on a line, `KEY: value`). It is set; writing one would replace it.
set_for_compose_only() {
    env_file_compose "$ENV_FILE" "$1" || return 1
    warn "$1 is set for compose on line $ENV_FILE_LINE of $ENV_FILE, but not on a KEY=value line of its own - nothing written for it. The host scripts and loadout-manager do not read it there: put it on its own line."
}

# How to write a value for KEY, which compose reads none of: prints "fill" (rewrite its
# KEY= lines, or append one if there is none) or "append" (only add a last line, which
# compose takes over any earlier one): where a rewrite would lose or cut off something, or
# not reach the line compose reads, the earlier lines are left as they are. Fails with 4,
# the reason on stderr, when a quote is never closed.
write_mode() {
    local rc=0 why found=0
    why=$(env_file_can_edit "$ENV_FILE" "$1" 2>&1) || rc=$?
    case "$rc" in
        0) env_file_assigns "$ENV_FILE" "$1" || found=$?
           case "$found" in
               0) echo fill ;;
               1) echo append ;;
               *) err "could not search $ENV_FILE for $1 - not written"; return 1 ;;
           esac ;;
        3) warn "$1: the earlier line in $ENV_FILE that names it is left as it is (it holds more than a KEY=value of $1); a new last line is added, which compose takes" >&2
           echo append ;;
        *) printf '%s\n' "$why" >&2
           return "$rc" ;;
    esac
}

# Every ensure_* starts with this: if sed cannot search docker/.env, the reader finds no
# value in it, and a key that has one would be taken for missing.
env_searchable() {
    local rc=0
    # after a failed write, keys look missing and would be generated anew
    [[ -z "$ENV_FILE_DAMAGED" ]] || { err "$ENV_FILE is incomplete (see above) - nothing written"; return 1; }
    env_file_complete "$ENV_FILE" || return 1   # also one an earlier run left
    env_file_assigns "$ENV_FILE" WORKSTATION_HOST || rc=$?
    (( rc < 2 )) && return 0
    err "could not search $ENV_FILE (sed failed) - nothing written"
    return 1
}

# Rewrite the KEY= lines of docker/.env as KEY=VALUE, through the same inode (not
# mv/sed -i: loadout-manager bind-mounts this single file). The new content is built
# first and written only if every step succeeded and it has as many lines as the old:
# the rewrite never adds or removes one. Needs pipefail (set above); prints no value.
env_fill() { # KEY VALUE
    local LC_ALL=C   # bytes, for the line count
    local assigns skip old new old_breaks new_breaks
    assigns=$(env_file_key_pattern "$1") || return 1
    skip=$(env_file_sed_skip "$ENV_FILE") || return 1
    old="$(cat "$ENV_FILE" && printf x)" || { err "could not read $ENV_FILE - not written"; return 1; }
    old="${old%x}"
    # `&& printf x`, not `; printf x`: the status has to be that of the pipeline
    new="$(printf '%s' "$old" | LC_ALL=C sed -E "${skip}/${assigns}/s|(^[^=]*=).*\$|\1$2|" && printf x)" \
        || { err "the rewrite of $1 failed - $ENV_FILE not written"; return 1; }
    new="${new%x}"
    old_breaks=${old//[!$'\n']/} new_breaks=${new//[!$'\n']/}
    if [[ "$new" != *"$2"* || ${#new_breaks} -ne ${#old_breaks} ]] \
            || { [[ "$old" == *$'\n' ]] && [[ "$new" != *$'\n' ]]; } \
            || { [[ "$old" != *$'\n' ]] && [[ "$new" == *$'\n' ]]; }; then
        err "the rewrite of $1 would lose lines of $ENV_FILE or not set it - not written"
        return 1
    fi
    env_file_write "$ENV_FILE" "$new"
}

# Add LINE as a new last line of docker/.env, ending an unterminated one first. The whole
# new content is built from a checked read and written by env_file_write. If that last line
# is only the word `export`, it is dropped: compose reads nothing from it at the very end
# of the file, but rejects the file once a line break follows.
env_append() { # LINE
    local LC_ALL=C content last
    content="$(cat "$ENV_FILE" && printf x)" || { err "could not read $ENV_FILE - not written"; return 1; }
    content="${content%x}"
    if [[ "$content" == *export ]]; then
        last=${content##*$'\n'}
        [[ ! "$last" =~ ^($'\xEF\xBB\xBF')?($_ENV_SPACE)*export$ ]] || content=${content:0:${#content}-${#last}}
    fi
    [[ -z "$content" || "$content" == *$'\n' ]] || content+=$'\n'
    env_file_write "$ENV_FILE" "$content$1"$'\n'
}

# Upgrade path for hosts whose docker/.env predates ALERTMANAGER_WEBHOOK_TOKEN (#161):
# add just that key, keep every other line byte-for-byte, never print the value.
ensure_webhook_token() {
    local key=ALERTMANAGER_WEBHOOK_TOKEN
    if [[ ! -f "$ENV_FILE" ]]; then
        err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
        return 1
    fi
    env_searchable || return 1
    local held=0
    reader_value_holds "$key" || held=$?
    (( held < 2 )) || return 1
    if (( ! held )); then
        log "$key already set in $ENV_FILE - leaving it"
        return 0
    fi
    # loadout-manager, which checks the token, reads KEY= lines only: one that just
    # compose reads would leave the webhook open, so a new line is added over it.
    local how=append
    if env_file_compose "$ENV_FILE" "$key"; then
        warn "$key is on line $ENV_FILE_LINE of $ENV_FILE, where loadout-manager does not read it: the webhook would stay unauthenticated. Adding a new token as the last line, which compose and loadout-manager both take."
    else
        how=$(write_mode "$key") || return $?
    fi
    local token
    token=$(openssl rand -hex 16) || return 1
    [[ -n "$token" ]] || return 1
    if [[ "$how" == fill ]]; then
        env_fill "$key" "$token" || return 1   # present but empty: fill it in
    else
        env_append "$key=$token" || return 1
    fi
    log "$key generated and written to $ENV_FILE"
    warn "Recreate alertmanager to pick it up:"
    warn "  docker compose -f docker/compose.monitoring.yml up -d alertmanager"
    warn "loadout-manager reads docker/.env per request: no restart needed."
}

# Add LANGFUSE_SALT (#197) to a docker/.env that has none; compose.storage.yml passes
# it to Langfuse as SALT, which langfuse:2 requires. Langfuse uses it only for the
# "fast" hash of API secret keys (sha256 of key + salt); every key also has a
# salt-independent bcrypt hash, so a new salt does not invalidate existing keys (the
# next request per key re-hashes it, see the CHANGELOG upgrade note). Rewritten in
# place like ensure_mcp_token; an existing value is NEVER replaced: it is what the
# fast hashes of the stored keys were made with. The value is not printed.
ensure_langfuse_salt() {
    if [[ ! -f "$ENV_FILE" ]]; then
        err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
        return 1
    fi
    env_searchable || return 1
    local held=0
    reader_value_holds LANGFUSE_SALT || held=$?
    (( held < 2 )) || return 1
    if (( ! held )); then
        log "LANGFUSE_SALT already set in $ENV_FILE"
        return 0
    fi
    ! set_for_compose_only LANGFUSE_SALT || return 0
    local how
    how=$(write_mode LANGFUSE_SALT) || return $?
    local salt
    salt=$(openssl rand -hex 32) || return 1
    [[ -n "$salt" ]] || return 1
    if [[ "$how" == fill ]]; then
        env_fill LANGFUSE_SALT "$salt" || return 1
    else
        env_append "LANGFUSE_SALT=${salt}" || return 1
    fi
    log "LANGFUSE_SALT generated and written to $ENV_FILE"
    warn "Recreate langfuse to use it: docker compose -f docker/compose.storage.yml up -d --force-recreate langfuse"
}

# Add MCP_AUTH_TOKEN (#138) to a docker/.env that predates it. Rewritten in
# place (not mv/sed -i): docker/.env is bind-mounted into loadout-manager as a
# single file and a new inode would detach the mount.
ensure_mcp_token() {
    if [[ ! -f "$ENV_FILE" ]]; then
        err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
        return 1
    fi
    env_searchable || return 1
    local held=0
    reader_value_holds MCP_AUTH_TOKEN || held=$?
    (( held < 2 )) || return 1
    if (( ! held )); then
        log "MCP_AUTH_TOKEN already set in $ENV_FILE"
        return 0
    fi
    ! set_for_compose_only MCP_AUTH_TOKEN || return 0
    local how
    how=$(write_mode MCP_AUTH_TOKEN) || return $?
    local token
    # `|| return 1`: callers run this under `||`, where set -e does not apply, and a
    # failed openssl must never write an empty token (or touch docker/.env at all).
    token=$(openssl rand -hex 32) || return 1
    [[ -n "$token" ]] || return 1
    if [[ "$how" == fill ]]; then
        env_fill MCP_AUTH_TOKEN "$token" || return 1
    else
        env_append "MCP_AUTH_TOKEN=${token}" || return 1
    fi
    log "MCP_AUTH_TOKEN generated and written to $ENV_FILE"
    warn "Recreate the consumers so they pick it up: mcp-filesystem, mcp-browser, mcp-fetch, mcp-code-exec (compose.agentic.yml), open-webui (compose.webui.yml)"
}

# Add each NAME that is missing or empty as a new 64-hex value (HEX_KEY_BYTES=n for
# 2n hex characters instead; ENSURE_VALUE=v for the value v). Same rules as
# ensure_mcp_token: rewritten in place, an existing value is NEVER replaced, values
# are not printed. Sets ADDED_KEYS=1 if anything was written.
ensure_hex_keys() {
    ADDED_KEYS=0
    if [[ ! -f "$ENV_FILE" ]]; then
        err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
        return 1
    fi
    env_searchable || return 1
    local name value how held
    for name in "$@"; do
        held=0
        reader_value_holds "$name" || held=$?
        (( held < 2 )) || return 1
        (( held )) || continue
        ! set_for_compose_only "$name" || continue
        how=$(write_mode "$name") || return $?
        value=${ENSURE_VALUE:-$(openssl rand -hex "${HEX_KEY_BYTES:-32}")} || return 1
        [[ -n "$value" ]] || return 1
        if [[ "$how" == fill ]]; then
            env_fill "$name" "$value" || return 1
        else
            env_append "${name}=${value}" || return 1
        fi
        log "$name generated and written to $ENV_FILE"
        ADDED_KEYS=1
    done
    return 0
}

# One token per MCP server (#215). Without them the servers fall back to the shared
# MCP_AUTH_TOKEN, so a failure here is not fatal. MCP_ACCEPT_LEGACY_TOKEN is not
# written: unset means the servers still accept the shared token, so clients that
# hold it keep working across the upgrade.
ensure_mcp_server_tokens() {
    ensure_hex_keys MCP_FILESYSTEM_TOKEN MCP_BROWSER_TOKEN MCP_CODE_EXEC_TOKEN MCP_FETCH_TOKEN || return 1
    if (( ! ADDED_KEYS )); then
        log "Per-server MCP tokens already set in $ENV_FILE"
        return 0
    fi
    warn "Each MCP server now has its own token (docs/runbooks/mcp-client-access.md)."
    local accept
    if ! accept="$(read_env_value "$ENV_FILE" MCP_ACCEPT_LEGACY_TOKEN)"; then
        warn "Could not read MCP_ACCEPT_LEGACY_TOKEN from $ENV_FILE. Unless it is set to 0 there, the shared MCP_AUTH_TOKEN still opens all four servers."
        return 0
    fi
    case "${accept,,}" in
        ""|1|true|yes|on)
            warn "The shared MCP_AUTH_TOKEN still opens all four servers, so existing clients keep working."
            warn "Move each client to its server's token, then set MCP_ACCEPT_LEGACY_TOKEN=0 in $ENV_FILE." ;;
    esac
}

# Add the Dify keys (#244) to a docker/.env that predates them: DIFY_INNER_API_KEY
# (dify-api <-> plugin daemon), DIFY_PLUGIN_DAEMON_KEY (dify-api -> plugin daemon)
# and DIFY_SANDBOX_API_KEY (dify-api -> dify-sandbox), and DIFY_REDIS_PASSWORD (dify-redis
# and its clients, #290). compose.agentic.yml passes them to Dify (empty without them;
# dify-redis refuses to start without its password). Also DIFY_INIT_PASSWORD (#329),
# which Dify asks for before its first-admin setup; Dify accepts at most 30 characters,
# so it is 15 bytes (30 hex). Harmless on an install that already has an admin.
ensure_dify_keys() {
    local added
    ensure_hex_keys DIFY_INNER_API_KEY DIFY_PLUGIN_DAEMON_KEY DIFY_SANDBOX_API_KEY DIFY_REDIS_PASSWORD || return $?
    added=$ADDED_KEYS
    HEX_KEY_BYTES=15 ensure_hex_keys DIFY_INIT_PASSWORD || return $?
    (( ! ADDED_KEYS )) || warn "Dify asks for DIFY_INIT_PASSWORD (docker/.env) before it creates its first admin; recreate dify-api to apply it"
    (( added || ADDED_KEYS )) || log "Dify keys already set in $ENV_FILE"
    return 0
}

# Add JUPYTER_TOKEN to a docker/.env that has none. compose.training.yml used to
# fall back to the token "changeme"; it now refuses to render without one, so a
# host that relied on the fallback needs a real token. Same rules as
# ensure_mcp_token: rewritten in place (docker/.env is bind-mounted into
# loadout-manager), an existing value is never rotated, the value is not printed.
ensure_jupyter_token() {
    if [[ ! -f "$ENV_FILE" ]]; then
        err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
        return 1
    fi
    env_searchable || return 1
    local held=0
    reader_value_holds JUPYTER_TOKEN || held=$?
    (( held < 2 )) || return 1
    if (( ! held )); then
        log "JUPYTER_TOKEN already set in $ENV_FILE"
        [[ "$(read_env_value "$ENV_FILE" JUPYTER_TOKEN)" != changeme ]] || warn "JUPYTER_TOKEN is the old default 'changeme'; replace it with a real token (left unchanged here)."
        return 0
    fi
    ! set_for_compose_only JUPYTER_TOKEN || return 0
    local how
    how=$(write_mode JUPYTER_TOKEN) || return $?
    local token
    token=$(openssl rand -hex 16) || return 1
    [[ -n "$token" ]] || return 1
    if [[ "$how" == fill ]]; then
        env_fill JUPYTER_TOKEN "$token" || return 1
    else
        env_append "JUPYTER_TOKEN=${token}" || return 1
    fi
    log "JUPYTER_TOKEN generated and written to $ENV_FILE"
    warn "The JupyterLab login token changed; recreate jupyterlab to use it (a loadout switch does that)."
}

# Add WEBUI_ADMIN_PASSWORD (#245) to a docker/.env that has none. Open WebUI makes the
# first person to sign up its admin, and the setup page is open to anyone who reaches
# :3000 until that happens. With WEBUI_ADMIN_EMAIL (default admin@kovati.local) and this
# password set, the container creates the admin itself at start, only while the user table
# is empty, so an existing install with users is untouched. Same rules as the other ensure_*
# functions: rewritten in place (docker/.env is bind-mounted into loadout-manager), an
# existing value is never replaced, the value is not printed.
ensure_webui_admin() {
    if [[ ! -f "$ENV_FILE" ]]; then
        err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
        return 1
    fi
    env_searchable || return 1
    local held=0
    reader_value_holds WEBUI_ADMIN_PASSWORD || held=$?
    (( held < 2 )) || return 1
    if (( ! held )); then
        log "WEBUI_ADMIN_PASSWORD already set in $ENV_FILE"
        return 0
    fi
    ! set_for_compose_only WEBUI_ADMIN_PASSWORD || return 0
    local how
    how=$(write_mode WEBUI_ADMIN_PASSWORD) || return $?
    local pw email
    pw=$(openssl rand -hex 16) || return 1
    [[ -n "$pw" ]] || return 1
    if [[ "$how" == fill ]]; then
        env_fill WEBUI_ADMIN_PASSWORD "$pw" || return 1
    else
        env_append "WEBUI_ADMIN_PASSWORD=${pw}" || return 1
    fi
    email="$(read_env_value "$ENV_FILE" WEBUI_ADMIN_EMAIL)" || email=""   # only named below
    log "WEBUI_ADMIN_PASSWORD generated and written to $ENV_FILE"
    warn "Open WebUI creates this admin (${email:-admin@kovati.local}) the next time open-webui starts, if it has no users;"
    warn "an install that already has users is not changed. Apply: docker compose -f docker/compose.webui.yml up -d open-webui"
    warn "Then sign in with that email and the password in docker/.env, and change the password under Settings > Account."
}

# Add OVERSEER_API_TOKEN (#291) to a docker/.env that has none. The OpenHands overseer
# (compose.codegen.yml, profile "overseer") refuses to start without it, and every API
# route but /health needs it as `Authorization: Bearer <token>`. Same rules as the other
# ensure_* functions: rewritten in place (docker/.env is bind-mounted into
# loadout-manager), an existing value is never replaced, the value is not printed.
ensure_overseer_token() {
    ensure_hex_keys OVERSEER_API_TOKEN || return 1
    if (( ! ADDED_KEYS )); then
        log "OVERSEER_API_TOKEN already set in $ENV_FILE"
        return 0
    fi
    warn "Start the overseer with it: bash scripts/deploy-phase11.sh"
    warn "  (a running overseer only picks up a new token when it is recreated: the same command does that)"
    warn "Clients (scripts/overseer.py) need it as OVERSEER_TOKEN; read it on the host with:"
    warn "  grep '^OVERSEER_API_TOKEN=' $ENV_FILE | cut -d= -f2-"
}

# The single sign-on keys of one app (#1150), where missing or empty. The values are made
# here and handed to Authentik by scripts/setup-sso.sh, so an existing one (also one made
# in Authentik by hand) is kept. A full run keeps them too: they are not in GENERATED_KEYS.
sso_prefix() { # APP
    case "$1" in
        grafana)    echo GRAFANA_OIDC ;;
        langfuse)   echo LANGFUSE_OIDC ;;
        open-webui) echo WEBUI_OIDC ;;
    esac
}

ensure_sso_keys() { # APP
    local prefix setting
    prefix=$(sso_prefix "$1")
    HEX_KEY_BYTES=20 ensure_hex_keys "${prefix}_CLIENT_ID" || return $?
    ensure_hex_keys "${prefix}_CLIENT_SECRET" || return $?
    [[ "$1" == open-webui ]] || return 0
    # compose.webui.yml takes every setting from docker/.env. Not here: merging accounts
    # by email, which the owner turns on for a while (docs/runbooks/authentik-https.md).
    for setting in \
        PROVIDER_URL=https://auth.ai.local/application/o/open-webui/.well-known/openid-configuration \
        REDIRECT_URI=https://webui.ai.local/oauth/oidc/login/callback \
        PROVIDER_NAME=Authentik \
        ENABLE_SIGNUP=false \
        HOST=auth.ai.local \
        CA_BUNDLE=/app/backend/data/oidc-ca-bundle.pem; do
        ENSURE_VALUE=${setting#*=} ensure_hex_keys "WEBUI_OIDC_${setting%%=*}" || return $?
    done
}

# Replace the client secret of one app. The old one stays valid in the running app's
# environment and in Authentik until scripts/setup-sso.sh has applied the new one and the
# app is recreated.
rotate_sso_secret() { # APP
    local key how secret
    key=$(sso_prefix "$1")_CLIENT_SECRET
    if [[ ! -f "$ENV_FILE" ]]; then
        err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
        return 1
    fi
    env_searchable || return 1
    how=$(write_mode "$key") || return $?
    secret=$(openssl rand -hex 32) || return 1
    [[ -n "$secret" ]] || return 1
    if [[ "$how" == fill ]]; then
        env_fill "$key" "$secret" || return 1
    else
        env_append "${key}=${secret}" || return 1
    fi
    log "$key replaced in $ENV_FILE"
}

# Set every app role that rejects its docker/.env password to that password (#475).
# docker/.env is the source of truth: it is what the consumers are started with.
# All roles are tested first; a database's old hashes are saved before its first
# ALTER ROLE, and nothing in it is changed if they cannot be. Values are not printed.
sync_db_role_passwords() {
    # shellcheck source=lib/db-roles.sh
    source "$REPO_ROOT/scripts/lib/db-roles.sh"
    if [[ ! -r "$ENV_FILE" ]]; then
        err "$ENV_FILE not found or not readable - run as its owner"
        return 1
    fi
    env_file_complete "$ENV_FILE" || return 1   # a cut password must not be set in a database
    if ! docker info >/dev/null 2>&1; then
        err "cannot reach docker (is it running, and are you in the docker group?) - nothing checked"
        return 1
    fi

    local rc=0 container admin role key consumer state password
    local -a stale=()
    while read -r container admin role key consumer <&3; do
        state=$(db_role_state "$ENV_FILE" "$container" "$role" "$key")
        case "$state" in
            ok)
                log "$container role $role already accepts $key" ;;
            rejected)
                password=$(db_role_env_value "$ENV_FILE" "$key")
                if (( ${#password} < 16 )); then
                    err "$container role $role: $key is shorter than 16 characters - not setting it"
                    rc=1
                else
                    stale+=("$container $admin $role $key $consumer")
                fi ;;
            absent|stopped)
                if [[ "$container" == postgres ]]; then
                    err "container postgres is $state: role $role not checked. Start it, then run this again"
                    rc=1
                elif [[ "$state" == stopped ]]; then
                    warn "$container is stopped: its $role role was not checked (start it and run this again)"
                else
                    log "$container is not deployed - skipped"
                fi ;;
            unset)
                # an older docker/.env has no N8N_DB_PASSWORD, and nothing logs in as n8n
                if [[ "$key" == N8N_DB_PASSWORD ]]; then
                    warn "$container role $role: $(db_role_reason "$state" "$key") - skipped"
                else
                    err "$container role $role: $(db_role_reason "$state" "$key")"
                    rc=1
                fi ;;
            *)
                err "$container role $role: $(db_role_reason "$state" "$key") - left unchanged"
                rc=1 ;;
        esac
    done 3<<<"$DB_ROLE_ROWS"

    local row db statement backup stamp changed=""
    local -a todo statements
    stamp=$(date +%Y%m%d-%H%M%S)
    for db in postgres dify-db; do
        todo=() statements=()
        for row in ${stale[@]+"${stale[@]}"}; do
            read -r container admin role key consumer <<<"$row"
            [[ "$container" == "$db" ]] || continue
            if ! statement=$(db_role_alter_statement "$container" "$admin" "$role"); then
                err "$container: could not read the current password hash of $role - nothing changed in $container"
                rc=1 todo=()
                break
            fi
            if [[ -z "$statement" ]]; then
                err "$container has no role $role: it was not initialised from init.sql (docs/troubleshooting-runbook.md)"
                rc=1
                continue
            fi
            todo+=("$row")
            statements+=("$statement")
        done
        (( ${#todo[@]} )) || continue

        read -r container admin role key consumer <<<"${todo[0]}"
        # *.bak-*: sync-and-deploy.ps1 neither sends nor deletes such a file
        if ! backup=$(umask 077; mktemp "docker/postgres-roles.bak-$stamp-$db-XXXXXX.sql") \
           || ! printf '%s\n' \
                "-- Password hashes of $db roles before init-secrets.sh --sync-db-role-passwords." \
                "-- Restore: docker exec -i $db psql -U $admin -d postgres -v ON_ERROR_STOP=1 < $backup" \
                "${statements[@]}" > "$backup"; then
            err "could not save the current hashes of $db - nothing changed in $db"
            rc=1
            continue
        fi
        log "current role hashes of $db saved to $backup (mode 600)"

        for row in "${todo[@]}"; do
            read -r container admin role key consumer <<<"$row"
            password=$(db_role_env_value "$ENV_FILE" "$key")
            if ! db_role_set_password "$container" "$admin" "$role" "$password"; then
                err "$container: ALTER ROLE $role failed"
                rc=1
                continue
            fi
            state=$(db_role_probe "$container" "$role" "$password")
            if [[ "$state" == ok ]]; then
                log "$container role $role set to $key and verified over the network"
                changed+=" $container/$role"
            else
                err "$container role $role was changed but still fails: $(db_role_reason "$state" "$key")"
                rc=1
            fi
        done
    done

    local compose="docker compose --env-file docker/.env -f docker/compose"
    if [[ "$changed" == *" postgres/langfuse"* ]]; then
        warn "Apply to Langfuse (recreates it only if its settings differ from docker/.env):"
        warn "  $compose.storage.yml up -d --no-deps langfuse"
    fi
    if [[ "$changed" == *" dify-db/dify"* ]]; then
        warn "Apply to Dify:"
        warn "  $compose.agentic.yml up -d --no-deps dify-api dify-worker dify-beat dify-plugin-daemon"
    fi
    if [[ -n "$changed" ]]; then
        warn "A rebuilt volume would be initialised from configs/postgres/init.sql: keep it current with"
        warn "  bash scripts/init-secrets.sh --render-postgres-init --force"
    fi
    return "$rc"
}

# Render-only modes: no prompts, no secret generation (used by deploy scripts).
if (( ENSURE_WEBHOOK )); then
    ensure_webhook_token
    exit $?
fi
if (( ENSURE_LANGFUSE_SALT )); then
    ensure_langfuse_salt
    exit $?
fi
if (( ENSURE_MCP_TOKEN )); then
    # The per-server MCP tokens (#215) and the Dify keys ride along: every caller of this flag (start-all, update,
    # deploy-phase05/08) is about to bring up compose.agentic.yml, which passes them to
    # Dify (#244). The exit status is the shared MCP token's alone (the MCP servers
    # restart-loop without a token): without per-server tokens they fall back to it, and
    # without the Dify keys only Dify is affected, so those just warn.
    ensure_mcp_token || exit $?
    ensure_mcp_server_tokens || warn "The per-server MCP tokens could not be added: the servers keep using the shared MCP_AUTH_TOKEN (run: bash scripts/init-secrets.sh --ensure-mcp-token)"
    ensure_dify_keys || warn "The Dify keys could not be added: Dify's plugin daemon, code sandbox and Redis (so all of Dify) will not work until they are set (run: bash scripts/init-secrets.sh --ensure-dify-keys)"
    [[ -z "$ENV_FILE_DAMAGED" ]] || exit 1   # not one of the failures to carry on from
    exit 0
fi
if (( ENSURE_DIFY_KEYS )); then
    ensure_dify_keys
    exit $?
fi
if (( ENSURE_JUPYTER_TOKEN )); then
    ensure_jupyter_token
    exit $?
fi
if (( ENSURE_WEBUI_ADMIN )); then
    ensure_webui_admin
    exit $?
fi
if (( ENSURE_OVERSEER_TOKEN )); then
    ensure_overseer_token
    exit $?
fi
if [[ -n "$ENSURE_SSO" ]]; then
    ensure_sso_keys "$ENSURE_SSO" || exit $?
    exit 0
fi

if [[ -n "$ROTATE_SSO" ]]; then
    rotate_sso_secret "$ROTATE_SSO" || exit $?
    exit 0
fi

if (( SYNC_DB_ROLES )); then
    sync_db_role_passwords
    exit $?
fi
if (( RENDER_SEARXNG )); then
    render_searxng_settings
    exit $?
fi
if (( RENDER_ONLY )); then
    render_postgres_init
    exit $?
fi

# ── Interactive entropy collection ────────────────────────────────────────────
collect_entropy() {
    local TARGET=48
    local BAR_W=40

    # /dev/tty exists as a node even with no controlling terminal (ssh -T, cron,
    # CI), where opening it fails; test that it can really be opened.
    if ! { : > /dev/tty; } 2>/dev/null; then
        openssl rand -hex 32
        return
    fi

    local count=0 pool="" i
    local TTY=/dev/tty

    printf '\n' > "$TTY"
    printf '  AI WORKSTATION  -  Secret Key Generation\n' > "$TTY"
    printf '  ------------------------------------------\n' > "$TTY"
    printf '\n' > "$TTY"
    printf '  Type random keys to seed the key generator.\n' > "$TTY"
    printf '  Avoid words, names, or patterns. Just mash keys.\n' > "$TTY"
    printf '\n' > "$TTY"

    local empty_bar=""
    for (( i=0; i<BAR_W; i++ )); do empty_bar+='.'; done
    printf "  [%s]   0%%" "$empty_bar" > "$TTY"

    while [[ $count -lt $TARGET ]]; do
        local ch ts
        ts=$(date +%s%N 2>/dev/null || date +%s)
        IFS= read -r -s -n1 ch < "$TTY" 2>/dev/null || ch=''
        pool="${pool}${ts}${ch}"
        count=$(( count + 1 ))

        local filled=$(( count * BAR_W / TARGET ))
        local empty=$(( BAR_W - filled ))
        local pct=$(( count * 100 / TARGET ))
        local bar=""
        for (( i=0; i<filled; i++ )); do bar+='#'; done
        for (( i=0; i<empty;  i++ )); do bar+='.'; done

        printf "\r  [%s] %3d%%" "$bar" "$pct" > "$TTY"
    done

    printf '\n\n' > "$TTY"

    printf '%s%s' "$pool" "$(openssl rand -hex 32)" | sha256sum | cut -c1-64
}

# ── Guard ─────────────────────────────────────────────────────────────────────
# Before the prompt: over a cut-short docker/.env, the keys to keep would be lost.
env_file_complete "$ENV_FILE" || exit 1
if [[ -f "$ENV_FILE" ]]; then
    warn "docker/.env already exists. Re-generating will break running services."
    read -rp "Regenerate all secrets? [y/N] " CONFIRM
    [[ "${CONFIRM,,}" != "y" ]] && { echo "Aborted."; exit 0; }
fi

# ── The lines of docker/.env to carry over ────────────────────────────────────
# Sets PRESERVED_LINES to the lines of FILE whose key is not in GENERATED_KEYS, as
# written, and kept_keys to their names; the last definition of a key wins. Found with
# the reader's pattern (lib/env-file.sh), so `export KEY=`, indented and `KEY =` lines
# count too. A quoted value that does not close on its line goes on, as compose reads
# it, up to the closing quote (_env_file_line, the reader's rule): the block is one
# entry, and nothing inside it is taken for a key. A BOM is not carried. Returns 1,
# naming at most the key that starts the line, if a quote is never closed, or if a line
# assigns more than one key: the entry would be kept or dropped by the first one alone.
collect_carried_lines() {
    # Bytes, not characters: under a UTF-8 locale `read` lets a stray lead byte at the
    # end of a line swallow the newline, which joins that line with the next one.
    local LC_ALL=C
    local assigns line entry key name shown bom=$'\xEF\xBB\xBF' n=0
    local _env_quote="" _env_key="" _env_names=""
    assigns=$(env_file_key_pattern '([A-Za-z_][A-Za-z0-9_]*)')
    local -A kept_line=()
    kept_keys=()
    while IFS= read -r line || [[ -n "$line" ]]; do
        line=${line#"$bom"} bom=""   # the first line only
        n=$((n + 1))
        entry=$line
        _env_file_line "$line"
        while [[ -n "$_env_quote" && "$_env_names" != *" "* ]]; do
            if ! IFS= read -r line && [[ -z "$line" ]]; then
                err "$1: the quoted value of $_env_key has no closing quote - nothing changed."
                err "  Compose cannot read such a file either: fix that line and run this again."
                return 1
            fi
            n=$((n + 1))
            entry+=$'\n'$line
            _env_file_line "$line"
        done
        if [[ "$_env_names" == *" "* ]]; then
            # After an unescaped quote inside a secret, its tail looks like a key, and
            # can be spelt like any: only the name that starts the line is printed.
            shown=${_env_names%% *}
            for name in ${_env_names#* }; do
                shown+=", (name not shown)"
            done
            err "$1: one line assigns more than one key ($shown), line $n - nothing changed."
            err "  Put each KEY=value on its own line and run this again."
            return 1
        fi
        [[ "$entry" =~ $assigns ]] || continue
        key=${BASH_REMATCH[4]}
        [[ "$GENERATED_KEYS" != *" $key "* ]] || continue
        [[ -n "${kept_line[$key]+x}" ]] || kept_keys+=("$key")
        kept_line[$key]=$entry
    done < "$1" || return 1
    for key in ${kept_keys[@]+"${kept_keys[@]}"}; do
        PRESERVED_LINES+="${kept_line[$key]}"$'\n'
    done
    PRESERVED_LINES=${PRESERVED_LINES%$'\n'}
}

# ── Back up the existing docker/.env and note the keys to carry over (#134) ───
# Everything below overwrites docker/.env. Keys this script does not generate
# (AUTHENTIK_TOKEN, HUGGINGFACE_TOKEN, VLLM_TAG, ...) would be lost with it.
# Keep this list in step with the heredoc that writes docker/.env (the test in
# scripts/tests/test-script-defects.sh fails on a key written twice).
GENERATED_KEYS=" GHCR_USER GHCR_TOKEN WEBUI_SECRET_KEY WEBUI_ADMIN_PASSWORD DIFY_SECRET_KEY DIFY_INNER_API_KEY DIFY_PLUGIN_DAEMON_KEY DIFY_SANDBOX_API_KEY DIFY_REDIS_PASSWORD DIFY_INIT_PASSWORD DIFY_DB_PASSWORD GF_ADMIN_PASSWORD MINIO_ROOT_PASSWORD POSTGRES_ADMIN_PASSWORD LANGFUSE_DB_PASSWORD N8N_DB_PASSWORD LANGFUSE_NEXTAUTH_SECRET LANGFUSE_SALT LABEL_STUDIO_PASSWORD JUPYTER_TOKEN UNSLOTH_STUDIO_PASSWORD UNSLOTH_JUPYTER_PASSWORD AUTHENTIK_PG_PASSWORD AUTHENTIK_REDIS_PASSWORD AUTHENTIK_SECRET_KEY MCP_AUTH_TOKEN MCP_FILESYSTEM_TOKEN MCP_BROWSER_TOKEN MCP_CODE_EXEC_TOKEN MCP_FETCH_TOKEN WORKSTATION_HOST "
PRESERVED_LINES=""
# The Alertmanager webhook bearer (#161) is generated below too: without it here a
# full re-run kept the old line and wrote a second one (#330).
GENERATED_KEYS+="ALERTMANAGER_WEBHOOK_TOKEN "
OLD_GHCR_USER=""
OLD_GHCR_TOKEN=""
# A fresh install has no client holding the shared MCP token, so it starts with the
# per-server tokens only (#215). An existing docker/.env keeps whatever it says.
MCP_FRESH_LINE="MCP_ACCEPT_LEGACY_TOKEN=0"
if [[ -f "$ENV_FILE" ]]; then
    MCP_FRESH_LINE=""
    collect_carried_lines "$ENV_FILE" || exit 1
    ENV_BACKUP="$ENV_FILE.bak-$(date +%Y%m%d-%H%M%S)"
    if ! ( umask 077; cp -p "$ENV_FILE" "$ENV_BACKUP" ); then
        err "could not back up $ENV_FILE to $ENV_BACKUP - not overwriting it"
        exit 1
    fi
    chmod 600 "$ENV_BACKUP"
    log "previous $ENV_FILE saved to $ENV_BACKUP"
    OLD_GHCR_USER=$(read_env_value "$ENV_FILE" GHCR_USER)
    OLD_GHCR_TOKEN=$(read_env_value "$ENV_FILE" GHCR_TOKEN)
    if [[ -n "$PRESERVED_LINES" ]]; then
        log "keeping key(s) this script does not generate: ${kept_keys[*]}"
    fi
fi

# ── Collect entropy ───────────────────────────────────────────────────────────
ENTROPY=$(collect_entropy)

{ printf '  Generating secrets...\n\n' > /dev/tty; } 2>/dev/null || true

# ── Generators ───────────────────────────────────────────────────────────────
gen32()  { printf '%s%s' "$ENTROPY" "$(openssl rand -hex 8)"  | sha256sum | cut -c1-32; }
gen64()  { printf '%s%s' "$ENTROPY" "$(openssl rand -hex 16)" | sha256sum | cut -c1-64; }
gen30()  { gen32 | cut -c1-30; }
gen60b() { printf '%s%s' "$ENTROPY" "$(openssl rand -hex 20)" | sha256sum | cut -c1-60; }

WEBUI_SECRET_KEY=$(gen64)
# Password of the Open WebUI admin the container creates at start while it has no users
# (#245). Only the initial password: changing it in Open WebUI does not update this line.
WEBUI_ADMIN_PASSWORD=$(gen32)
# N8N_ENCRYPTION_KEY is intentionally not set here — n8n generates and persists
# its own key in /data/n8n/config on first start. Injecting an env var causes
# mismatch failures if the var ever changes after first init.
DIFY_SECRET_KEY=$(gen64)
DIFY_INNER_API_KEY=$(gen64)
DIFY_PLUGIN_DAEMON_KEY=$(gen64)
DIFY_SANDBOX_API_KEY=$(gen64)
# dify-redis password (#290); hex, so it can sit in CELERY_BROKER_URL unescaped
DIFY_REDIS_PASSWORD=$(gen64)
# Asked by Dify before its first-admin setup (#329); Dify accepts at most 30 characters
DIFY_INIT_PASSWORD=$(gen30)
# Bearer tokens for the MCP servers (#138, #164), one per server (#215), sent by
# loadout-manager and Open WebUI; MCP_AUTH_TOKEN is the fallback for an unset one.
# `--ensure-mcp-token` adds them to an existing docker/.env.
MCP_AUTH_TOKEN=$(gen64)
MCP_FILESYSTEM_TOKEN=$(gen64)
MCP_BROWSER_TOKEN=$(gen64)
MCP_CODE_EXEC_TOKEN=$(gen64)
MCP_FETCH_TOKEN=$(gen64)
DIFY_DB_PASSWORD=$(gen32)
GF_ADMIN_PASSWORD=$(gen32)
# Bearer secret Alertmanager sends to loadout-manager's /api/alerts/webhook (#161)
ALERTMANAGER_WEBHOOK_TOKEN=$(gen32)
MINIO_ROOT_PASSWORD=$(gen32)
POSTGRES_ADMIN_PASSWORD=$(gen32)
LANGFUSE_DB_PASSWORD=$(gen32)
# n8n itself runs on SQLite (compose.agentic.yml); this is only the password of the
# n8n role in the shared postgres, kept in docker/.env so it is recoverable.
N8N_DB_PASSWORD=$(gen32)
LANGFUSE_NEXTAUTH_SECRET=$(gen64)
# Langfuse SALT (API-key fast hash). Fresh installs only; an existing install keeps its
# value through `--ensure-langfuse-salt`, which never rotates.
LANGFUSE_SALT=$(gen64)
LABEL_STUDIO_PASSWORD=$(gen32)
JUPYTER_TOKEN=$(gen32)
UNSLOTH_STUDIO_PASSWORD=$(gen32)
UNSLOTH_JUPYTER_PASSWORD=$(gen32)
AUTHENTIK_PG_PASSWORD=$(gen32)
AUTHENTIK_REDIS_PASSWORD=$(gen32)
AUTHENTIK_SECRET_KEY=$(gen60b)

# ── Collect ghcr.io credentials ──────────────────────────────────────────────
echo ""
echo "  GitHub Container Registry (ghcr.io)"
echo "  ─────────────────────────────────────"
echo "  Required for auth-gated images (e.g. kohya-ss)."
echo "  Create a token at: GitHub → Settings → Developer settings"
echo "  → Personal access tokens (classic) → check 'read:packages'"
echo "  Leave blank to skip (you can add it to docker/.env later)."
echo ""
while true; do
    read -rp "  GitHub username: " GHCR_USER \
        && read -rsp "  GitHub PAT (read:packages, not shown): " GHCR_TOKEN \
        || { echo ""; err "no answer for the GitHub username and PAT - docker/.env not written"; exit 1; }
    # -s above: the token is not echoed to the terminal (or its scrollback)
    echo ""
    echo ""
    # One without the other is no login, and would replace a saved pair.
    [[ -n "$GHCR_USER" && -z "$GHCR_TOKEN" ]] || [[ -z "$GHCR_USER" && -n "$GHCR_TOKEN" ]] || break
    warn "The username and the PAT belong together: enter both, or leave both blank to"
    if [[ -n "$OLD_GHCR_USER$OLD_GHCR_TOKEN" ]]; then
        warn "keep the ones in the previous docker/.env."
    else
        warn "skip this."
    fi
done
# Blank answers keep what the previous docker/.env had.
if [[ -z "$GHCR_USER" && -z "$GHCR_TOKEN" ]]; then
    GHCR_USER="$OLD_GHCR_USER"
    GHCR_TOKEN="$OLD_GHCR_TOKEN"
    [[ -n "$GHCR_TOKEN" ]] && log "kept the GHCR credentials from the previous docker/.env"
fi

# ── Write docker/.env ─────────────────────────────────────────────────────────
# Never readable by others, not even for a moment: an existing file is set to 600
# before it is rewritten, and a new one is created 600 (umask 077). Rewritten in
# place, not replaced: loadout-manager bind-mounts this single file, and a new
# inode would not reach the container. The whole content is built first and written
# by env_file_write, so a full disk does not leave a cut-short file without a copy.
new_env_content() {
    cat <<EOF
# AI Workstation secrets — generated $(date -u +%Y-%m-%dT%H:%M:%SZ)
# DO NOT COMMIT. scripts/backup.sh copies it (mode 600) into each backup as docker-env.

GHCR_USER=${GHCR_USER}
GHCR_TOKEN=${GHCR_TOKEN}

WEBUI_SECRET_KEY=${WEBUI_SECRET_KEY}
WEBUI_ADMIN_PASSWORD=${WEBUI_ADMIN_PASSWORD}
DIFY_SECRET_KEY=${DIFY_SECRET_KEY}
DIFY_INNER_API_KEY=${DIFY_INNER_API_KEY}
DIFY_PLUGIN_DAEMON_KEY=${DIFY_PLUGIN_DAEMON_KEY}
DIFY_SANDBOX_API_KEY=${DIFY_SANDBOX_API_KEY}
DIFY_REDIS_PASSWORD=${DIFY_REDIS_PASSWORD}
DIFY_INIT_PASSWORD=${DIFY_INIT_PASSWORD}
MCP_AUTH_TOKEN=${MCP_AUTH_TOKEN}
MCP_FILESYSTEM_TOKEN=${MCP_FILESYSTEM_TOKEN}
MCP_BROWSER_TOKEN=${MCP_BROWSER_TOKEN}
MCP_CODE_EXEC_TOKEN=${MCP_CODE_EXEC_TOKEN}
MCP_FETCH_TOKEN=${MCP_FETCH_TOKEN}
${MCP_FRESH_LINE}
DIFY_DB_PASSWORD=${DIFY_DB_PASSWORD}
GF_ADMIN_PASSWORD=${GF_ADMIN_PASSWORD}
ALERTMANAGER_WEBHOOK_TOKEN=${ALERTMANAGER_WEBHOOK_TOKEN}
MINIO_ROOT_PASSWORD=${MINIO_ROOT_PASSWORD}
POSTGRES_ADMIN_PASSWORD=${POSTGRES_ADMIN_PASSWORD}
LANGFUSE_DB_PASSWORD=${LANGFUSE_DB_PASSWORD}
N8N_DB_PASSWORD=${N8N_DB_PASSWORD}
LANGFUSE_NEXTAUTH_SECRET=${LANGFUSE_NEXTAUTH_SECRET}
LANGFUSE_SALT=${LANGFUSE_SALT}
LABEL_STUDIO_PASSWORD=${LABEL_STUDIO_PASSWORD}
JUPYTER_TOKEN=${JUPYTER_TOKEN}
UNSLOTH_STUDIO_PASSWORD=${UNSLOTH_STUDIO_PASSWORD}
UNSLOTH_JUPYTER_PASSWORD=${UNSLOTH_JUPYTER_PASSWORD}
AUTHENTIK_PG_PASSWORD=${AUTHENTIK_PG_PASSWORD}
AUTHENTIK_REDIS_PASSWORD=${AUTHENTIK_REDIS_PASSWORD}
AUTHENTIK_SECRET_KEY=${AUTHENTIK_SECRET_KEY}

# Address browsers/clients use to reach this host: an IP or a hostname such as
# kovati.lan. Change it here only (README "Changing the workstation host").
WORKSTATION_HOST=${WORKSTATION_HOST}
EOF
}
ENV_CONTENT="$(new_env_content && printf x)" \
    || { err "could not put together the new $ENV_FILE - not written"; exit 1; }
ENV_CONTENT="${ENV_CONTENT%x}"
if [[ -n "$PRESERVED_LINES" ]]; then
    ENV_CONTENT+=$'\n# Kept from the previous docker/.env (not generated by init-secrets.sh)\n'"$PRESERVED_LINES"$'\n'
fi
ENV_IS_NEW=0
if [[ -f "$ENV_FILE" ]]; then
    chmod 600 "$ENV_FILE"
else
    ( umask 077; : > "$ENV_FILE" ) || { err "could not create $ENV_FILE"; exit 1; }
    ENV_IS_NEW=1
fi
DB_EXISTS_HINT="  If Postgres already has its data, its roles keep the old passwords: docs/runbooks/rotate-postgres-passwords.md"
if ! env_file_write "$ENV_FILE" "$ENV_CONTENT"; then
    if [[ -n "$ENV_FILE_DAMAGED" ]]; then
        err "After restoring it, also run scripts/init-secrets.sh with --render-postgres-init --force, then with --render-searxng"
        err "$DB_EXISTS_HINT"
    elif (( ENV_IS_NEW )); then
        rm -f "$ENV_FILE"   # the empty file made above: nothing to keep
    fi
    exit 1
fi
chmod 600 "$ENV_FILE"
log "docker/.env written (mode 600)"

# configs/authentik/.env is no longer written: nothing reads it (compose.auth.yml
# takes the Authentik secrets from docker/.env). An old copy is left alone;
# reset-secrets.sh removes it.

# ── Render configs/postgres/init.sql (SQL needs literal passwords) ────────────
if ! render_postgres_init; then
    err "init.sql was not rendered, but docker/.env already has the new secrets. Do not run"
    err "  this again without an argument: it would make new ones. Fix the cause, then run:"
    err "  bash scripts/init-secrets.sh --render-postgres-init --force"
    err "  bash scripts/init-secrets.sh --render-searxng"
    err "$DB_EXISTS_HINT"
    exit 1
fi

# ── Render configs/searxng/settings.yml ──────────────────────────────────────
render_searxng_settings || warn "SearXNG settings.yml was not rendered (see above)"

# ── Gitignore ─────────────────────────────────────────────────────────────────
for entry in "docker/.env" "configs/authentik/.env" "configs/postgres/init.sql" "configs/searxng/settings.yml"; do
    if ! grep -qF "$entry" .gitignore 2>/dev/null; then
        [[ -z "$(tail -c1 .gitignore 2>/dev/null)" ]] || printf '\n' >> .gitignore
        echo "$entry" >> .gitignore
    fi
done
log ".gitignore updated"

# ── Summary ───────────────────────────────────────────────────────────────────
# Names only: the values are not printed, so they do not end up in terminal
# scrollback, tmux/screen logs or CI output. Read one when you need it.
echo ""
echo "  Credentials are in docker/.env (mode 600). The ones you log in with:"
echo "  ------------------------------------------"
printf "  %-30s  %s\n" "Open WebUI admin:"          "$(read_env_value "$ENV_FILE" WEBUI_ADMIN_EMAIL | grep . || echo admin@kovati.local) / WEBUI_ADMIN_PASSWORD"
printf "  %-30s  %s\n" "Grafana admin:"             "admin / GF_ADMIN_PASSWORD"
printf "  %-30s  %s\n" "MinIO root:"                "admin / MINIO_ROOT_PASSWORD"
printf "  %-30s  %s\n" "Postgres admin:"            "admin / POSTGRES_ADMIN_PASSWORD"
printf "  %-30s  %s\n" "Label Studio:"              "LABEL_STUDIO_PASSWORD"
printf "  %-30s  %s\n" "JupyterLab token:"          "JUPYTER_TOKEN"
echo ""
echo "  Show one:  grep '^GF_ADMIN_PASSWORD=' docker/.env | cut -d= -f2-"
echo ""
warn "docker/.env is plaintext on disk — keep it out of git. scripts/backup.sh copies it"
warn "(mode 600) into every backup as docker-env, so protect the backups like the file."
[[ -n "${ENV_BACKUP:-}" ]] && warn "$ENV_BACKUP holds the previous secrets - delete it once nothing needs them."
echo ""
echo "Next steps:"
echo "  bash scripts/setup-storage.sh"
echo "  bash scripts/deploy-all.sh"
echo ""
