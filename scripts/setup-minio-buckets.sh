#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Create the MinIO buckets the platform expects, and the outputs lifecycle rule.
#
#   models    model weights and checkpoints
#   loras     LoRA adapters
#   datasets  training datasets
#   outputs   generation outputs (objects expire after 90 days, see below)
#   backups   scripts/backup.sh mirrors each run to backups/<run>/
#
# Idempotent, so safe to re-run (deploy-phase09.sh runs it on every deploy).
#
# Expiry on outputs: without OUTPUTS_EXPIRY_DAYS, a 90-day rule is added only if
# the bucket has no expiry rule (in days or by date), and an existing one is kept.
# With it set, the rule this script added (whole bucket, a number of days and
# nothing else) is changed to that many days and extra copies of it are removed.
# A rule you added by hand with mc for the whole bucket with only a number of days
# looks the same, so it is changed or removed too. Rules with a prefix, tags, size
# limits, an expiry date, other actions or a name of their own are never changed
# or removed.
#
# Runs the MinIO client (mc) that ships inside the minio server image, via
# `docker exec`, so nothing has to be installed on the host and no separate mc
# image is needed (MinIO no longer publishes images to Docker Hub or quay.io).
# Credentials come from docker/.env (MINIO_ROOT_PASSWORD; user "admin" as in
# compose.storage.yml), are passed into the container as environment variables
# and reach mc on stdin, never on a command line. The lifecycle rules are read
# with python3 on the host (the minio image has no grep or jq).
#
# Usage: bash scripts/setup-minio-buckets.sh [--check]
#   --check   report what is missing or differs and exit 1 if a run without
#             --check would change it; change nothing
#
# Overrides: MINIO_ROOT_USER (admin), MINIO_ROOT_PASSWORD (from docker/.env),
#            MINIO_CONTAINER (minio), OUTPUTS_EXPIRY_DAYS (90, whole days),
#            DOCKER_CALL_TIMEOUT (30, seconds for one docker call; five times that
#            for the call that logs in and checks the buckets)
#
# Exit: 0 ok, 1 something missing or different (--check), a step failed, or a docker
#       call got no answer in time, 2 usage, 3 minio not running or not answering, or
#       the credentials are rejected

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUCKETS=(models loras datasets outputs backups)

CHECK_ONLY=0
case "${1:-}" in
    "") ;;
    --check) CHECK_ONLY=1 ;;
    -h|--help) sed -n '3,41p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown argument: $1 (usage: $0 [--check])" >&2; exit 2 ;;
esac

# Set by the caller: change an existing period. Unset: keep it.
EXPIRY_ASKED="${OUTPUTS_EXPIRY_DAYS:-}"
EXPIRY_DAYS="${OUTPUTS_EXPIRY_DAYS:-90}"
if [[ ! "$EXPIRY_DAYS" =~ ^[1-9][0-9]{0,4}$ ]]; then
    echo "ERROR: OUTPUTS_EXPIRY_DAYS must be a number of days from 1 to 99999, not '$EXPIRY_DAYS'" >&2
    exit 2
fi

# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"   # env_file_value
if [ -z "${MINIO_ROOT_PASSWORD:-}" ]; then
    MINIO_ROOT_PASSWORD="$(env_file_value "$REPO_ROOT/docker/.env" MINIO_ROOT_PASSWORD)"
fi
if [ -z "${MINIO_ROOT_PASSWORD:-}" ]; then
    echo "ERROR: MINIO_ROOT_PASSWORD is not set and not found in docker/.env" >&2
    echo "       Run scripts/init-secrets.sh first." >&2
    exit 1
fi

command -v docker >/dev/null 2>&1 || { echo "ERROR: docker not found" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "ERROR: python3 not found" >&2; exit 1; }

MINIO_CONTAINER="${MINIO_CONTAINER:-minio}"
# A time limit on every docker call: deploy-phase09.sh must not wait for ever.
# shellcheck source=lib/docker-limit.sh
source "$REPO_ROOT/scripts/lib/docker-limit.sh"
# shellcheck disable=SC2329  # called by lib/docker-limit.sh
docker_gave_up() {
    if [ "$1" = exec ]; then   # inspect answered just before, so most likely mc waits
        echo "ERROR: MinIO is not answering: 'docker exec' gave no answer in ${DOCKER_LIMIT}s. Look at: docker logs $MINIO_CONTAINER"
    else
        echo "ERROR: Docker does not answer (docker $1, waited ${DOCKER_LIMIT}s)"
    fi
}
if [ "$(docker inspect -f '{{.State.Running}}' "$MINIO_CONTAINER" 2>/dev/null)" != "true" ]; then
    echo "ERROR: container '$MINIO_CONTAINER' is not running (deploy-phase09.sh starts it)" >&2
    exit 3
fi

export MINIO_ROOT_USER="${MINIO_ROOT_USER:-admin}"
export MINIO_ROOT_PASSWORD
export BUCKETS_LIST="${BUCKETS[*]}"
export CHECK_ONLY

# The body runs inside the minio container (POSIX sh).
read -r -d '' MC_SCRIPT <<'SH' || true
set -u
# Without keys on the command line mc reads them from stdin, one per line, as
# they are. As arguments, any user on the host could read them in `ps` (#407).
# The alias is saved either way; backup.sh uses it.
# Exit 3: the keys are refused. 4: no login for another reason, tried 5 times as
# MinIO may still be starting.
tries=1
while ! err=$(mc alias set local http://localhost:9000 2>&1 >/dev/null <<KEYS
$MINIO_ROOT_USER
$MINIO_ROOT_PASSWORD
KEYS
); do
    case $err in
    *"Invalid secret key"* | *"Invalid access key"*)
        # own message instead of mc's
        echo "ERROR: cannot log in to MinIO: mc refuses the user name or password as too short" >&2
        exit 3 ;;
    *"request signature we calculated does not match"* | *"Access Key Id you provided does not exist"*)
        echo "ERROR: cannot log in to MinIO: $err" >&2; exit 3 ;;
    esac
    if [ "$tries" -ge 5 ]; then
        echo "ERROR: MinIO is not answering yet: $err" >&2; exit 4
    fi
    tries=$((tries + 1))
    sleep 2
done
rc=0
for b in $BUCKETS_LIST; do
    if mc ls "local/$b" >/dev/null 2>&1; then
        echo "  ok       bucket $b"
    elif [ "$CHECK_ONLY" = 1 ]; then
        echo "  MISSING  bucket $b"; rc=1
    elif mc mb --ignore-existing "local/$b" >/dev/null; then
        echo "  created  bucket $b"
    else
        echo "  FAILED   bucket $b" >&2; rc=1
    fi
done
exit $rc
SH

# Reads `mc ilm rule ls --json` and prints the rules that expire the whole bucket,
# one per line: "own|other|date Enabled|Disabled <days, or the date> <id>". "own"
# is exactly what this script adds: expiry in days and nothing else, under an ID
# mc made up. Rules with a filter or prefix are not listed, so nothing below can
# touch them. Nor are rules that only remove old versions, delete markers or
# unfinished uploads.
read -r -d '' RULES_PY <<'PY' || true
import json, re, sys
try:
    doc = json.load(sys.stdin)
    if doc["status"] != "success":
        cause = doc["error"]["cause"]
        if ((cause.get("error") or {}).get("Code") == "NoSuchLifecycleConfiguration"
                or cause["message"] == "lifecycle configuration not set"):
            sys.exit(0)
        sys.exit(cause["message"])
    for rule in doc["config"]["Rules"]:
        if rule.get("Filter") or rule.get("Prefix"):
            continue
        expiration = rule.get("Expiration", {})
        days = [int(part["Days"]) for part in (expiration, rule.get("AllVersionsExpiration", {}))
                if part.get("Days")]
        if days:
            own = (set(rule) == {"Expiration", "ID", "Status"} and set(expiration) == {"Days"}
                   and re.fullmatch("[0-9a-v]{20}", rule["ID"]))
            print("own" if own else "other", rule["Status"], min(days), rule["ID"] if own else "-")
        elif expiration.get("Date"):
            print("date", rule["Status"], expiration["Date"][:10], "-")
except (AttributeError, KeyError, TypeError, ValueError):
    sys.exit("unexpected answer from mc")
PY

mc_in() { docker exec "$MINIO_CONTAINER" mc "$@"; }

add_expiry_rule() {
    if ! mc_in ilm rule add --expire-days "$EXPIRY_DAYS" local/outputs >/dev/null; then
        echo "  FAILED   outputs expiry rule" >&2
        return 1
    fi
    echo "  created  outputs expiry $EXPIRY_DAYS days"
}

# The expiry on outputs; returns 1 if it is missing or differs (--check) or a
# change failed. It edits a rule before it removes any, so a failure part way
# never leaves the bucket without one.
outputs_expiry() {
    local json rules kind status days id i keep=0
    local shortest="" other="" disabled=""
    local own_ids=() own_days=() dates=()

    json=$(mc_in ilm rule ls --json local/outputs) || true   # the answer says why
    if ! rules=$(python3 -c "$RULES_PY" <<<"$json" 2>&1); then
        echo "  FAILED   cannot read the lifecycle rules of outputs: $rules" >&2
        return 1
    fi
    while read -r kind status days id; do
        [ -n "$kind" ] || continue
        if [ "$status" != Enabled ]; then disabled=1; continue; fi
        if [ "$kind" = date ]; then dates+=("$days"); continue; fi
        if [ -z "$shortest" ] || (( days < shortest )); then shortest=$days; fi
        if [ "$kind" = own ]; then
            own_ids+=("$id"); own_days+=("$days")
        elif [ -z "$other" ] || (( days < other )); then
            other=$days
        fi
    done <<<"$rules"

    # A rule by date is never changed, with the variable or without it.
    if (( ${#dates[@]} )); then
        echo "  note     a rule this script did not add expires everything in outputs from ${dates[*]}; left as it is"
    fi

    if [ -z "$EXPIRY_ASKED" ]; then
        if [ "$shortest" = "$EXPIRY_DAYS" ]; then
            echo "  ok       outputs expiry $shortest days"
        elif [ -n "$shortest" ] && [ "$shortest" = "$other" ]; then
            echo "  kept     outputs expiry $shortest days, from a rule this script did not add"
        elif [ -n "$shortest" ]; then
            echo "  kept     outputs expiry $shortest days, not the default $EXPIRY_DAYS (set OUTPUTS_EXPIRY_DAYS to change it)"
        elif (( ${#dates[@]} )); then
            echo "  kept     no $EXPIRY_DAYS-day rule added beside it (set OUTPUTS_EXPIRY_DAYS to add one)"
        elif [ -n "$disabled" ]; then
            echo "  kept     outputs expiry is off: the rule is disabled (set OUTPUTS_EXPIRY_DAYS to add one)"
        elif [ "$CHECK_ONLY" = 1 ]; then
            echo "  MISSING  outputs expiry $EXPIRY_DAYS days"; return 1
        else
            add_expiry_rule; return
        fi
        if (( ${#own_ids[@]} > 1 )); then
            echo "  note     outputs has ${#own_ids[@]} expiry rules (days: ${own_days[*]}); the shortest wins." \
                 "Set OUTPUTS_EXPIRY_DAYS to leave one"
        fi
        return 0
    fi

    if [ -n "$other" ] && (( other < EXPIRY_DAYS )); then
        echo "  note     another rule, not added by this script, expires outputs after $other days; left as it is"
    fi
    if (( ${#own_ids[@]} == 0 )); then
        if [ "$shortest" = "$EXPIRY_DAYS" ]; then
            echo "  ok       outputs expiry $EXPIRY_DAYS days"
        elif [ "$CHECK_ONLY" = 1 ]; then
            echo "  MISSING  outputs expiry $EXPIRY_DAYS days${shortest:+ (found $shortest days)}"; return 1
        else
            add_expiry_rule; return
        fi
        return 0
    fi
    if (( ${#own_ids[@]} == 1 )) && [ "${own_days[0]}" = "$EXPIRY_DAYS" ]; then
        echo "  ok       outputs expiry $EXPIRY_DAYS days"
        return 0
    fi
    if [ "$CHECK_ONLY" = 1 ]; then
        echo "  DIFFERS  outputs expiry: wanted $EXPIRY_DAYS days, found ${own_days[*]}"
        return 1
    fi

    for i in "${!own_ids[@]}"; do
        [ "${own_days[i]}" != "$EXPIRY_DAYS" ] || keep=$i
    done
    if [ "${own_days[keep]}" != "$EXPIRY_DAYS" ] &&
       ! mc_in ilm rule edit --id "${own_ids[keep]}" --expire-days "$EXPIRY_DAYS" local/outputs >/dev/null; then
        echo "  FAILED   changing outputs expiry from ${own_days[keep]} to $EXPIRY_DAYS days" >&2
        return 1
    fi
    for i in "${!own_ids[@]}"; do
        (( i != keep )) || continue
        if ! mc_in ilm rule rm --id "${own_ids[i]}" local/outputs >/dev/null; then
            echo "  FAILED   removing the old ${own_days[i]}-day rule of outputs; the shortest rule wins" >&2
            return 1
        fi
    done
    echo "  changed  outputs expiry $EXPIRY_DAYS days (was ${own_days[*]})"
}

echo "MinIO buckets (container $MINIO_CONTAINER):"
set +e
# This one call holds up to 5 login tries and the buckets: a longer limit, or tries
# that fail slowly would read as no answer.
DOCKER_LIMIT=$((DOCKER_LIMIT * 5)) docker exec \
    -e MINIO_ROOT_USER -e MINIO_ROOT_PASSWORD \
    -e BUCKETS_LIST -e CHECK_ONLY \
    "$MINIO_CONTAINER" sh -c "$MC_SCRIPT"
rc=$?
set -e

# The login above saved the alias, so mc needs no password from here on.
# A missing outputs bucket is reported above.
if (( rc == 0 )) || { (( rc == 1 )) && mc_in ls local/outputs >/dev/null 2>&1; }; then
    outputs_expiry || rc=1
fi

case $rc in
    0) echo "MinIO buckets: OK" ;;
    1) if [ "$CHECK_ONLY" = 1 ]; then echo "MinIO buckets: missing or different items (run without --check to apply)"
       else echo "MinIO buckets: one or more steps FAILED" >&2; fi ;;
    3) echo "Check MINIO_ROOT_PASSWORD in docker/.env matches the running minio container." >&2 ;;
    4) echo "Nothing was checked or changed. Look at: docker logs $MINIO_CONTAINER   then run this again." >&2
       rc=3 ;;
    *) echo "ERROR: mc exited with $rc" >&2 ;;
esac
exit $rc
