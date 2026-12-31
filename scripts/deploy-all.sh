#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Full-stack deployment orchestrator. Run on the workstation as kasemo.
#
# Usage:
#   bash scripts/deploy-all.sh                        # deploy phases 03–14
#   bash scripts/deploy-all.sh --from 08              # start from phase 08
#   bash scripts/deploy-all.sh --from 08 --to 10      # phases 08–10 only
#   bash scripts/deploy-all.sh --phase 13             # single phase
#   bash scripts/deploy-all.sh --validate             # run validate-phaseNN.sh after each deploy
#   bash scripts/deploy-all.sh --dry-run              # list phases that would run, no exec
#   bash scripts/deploy-all.sh --keep-going           # on a failed phase, continue without asking
#
# Phase numbers may be written with or without a leading zero (08 = 8).
# Without a terminal, a failed phase stops the run unless --keep-going is given.
# Phase 14 (systemd setup) calls sudo — run with a user that has sudo access.
# A run that stops at a failed phase, or is interrupted, names the phases that did
# not run and the command to go on.
#
# Exit: 0 every phase in the range ran (and passed --validate), 1 bad arguments or
#       pre-flight, a phase failed or failed validation, or a phase was skipped or
#       not validated because its script is missing. Phase 14 has no validation script.
#       What a phase noted as a failed step or as left for you to do is repeated in the
#       summary (still 0). Not every warning is: read the phases' output too.

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh" # DISABLED_SERVICES (#385)

# ── Defaults ──────────────────────────────────────────────────────────────────
FROM_PHASE=3
TO_PHASE=14
SINGLE_PHASE=""
VALIDATE=false
DRY_RUN=false
FAILED_PHASES=()
SKIPPED_PHASES=()
VALIDATION_FAILED=()
NOT_VALIDATED=()
PHASE_WARNINGS=()

# ── Argument parsing ──────────────────────────────────────────────────────────
# phase_number <option> <value>: the value as a decimal phase number. "08" is 8:
# bash arithmetic would read a leading zero as octal, and 08/09 are not octal.
phase_number() {
    local opt=$1 val=${2:-}
    if [[ -z "$val" ]]; then
        echo "ERROR: $opt needs a phase number (3-14)" >&2; exit 1
    fi
    if [[ ! "$val" =~ ^[0-9]+$ ]]; then
        echo "ERROR: $opt: '$val' is not a phase number (3-14)" >&2; exit 1
    fi
    val=$((10#$val))
    if (( val < 3 || val > 14 )); then
        echo "ERROR: $opt: phase $val does not exist (phases are 3-14)" >&2; exit 1
    fi
    echo "$val"
}

KEEP_GOING=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --from)       FROM_PHASE=$(phase_number "$1" "${2:-}"); shift 2 ;;
        --to)         TO_PHASE=$(phase_number "$1" "${2:-}");   shift 2 ;;
        --phase)      SINGLE_PHASE=$(phase_number "$1" "${2:-}")
                      FROM_PHASE=$SINGLE_PHASE; TO_PHASE=$SINGLE_PHASE; shift 2 ;;
        --validate)   VALIDATE=true;   shift ;;
        --dry-run)    DRY_RUN=true;    shift ;;
        --keep-going) KEEP_GOING=true; shift ;;
        --help|-h)
            sed -n '3,25p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

if (( FROM_PHASE > TO_PHASE )); then
    echo "ERROR: --from $FROM_PHASE is after --to $TO_PHASE; nothing to run" >&2
    exit 1
fi

# ── Phase definitions ─────────────────────────────────────────────────────────
# Each entry: "phase_number|display_name|deploy_script|notes"
# deploy_script is relative to REPO_ROOT.
# notes are printed before running (pre-flight info).
declare -a PHASES=(
    "3|Text Inference (vLLM Qwen3.8-27B + embeddings)|scripts/deploy-phase03.sh|Downloads Qwen3.8-27B-FP8 (~31 GB) on first run. Stops pair A/B and Ollama."
    "4|Image Inference (Rembg; ComfyUI comes with the image-studio loadout)|scripts/deploy-phase04.sh|"
    "5|Open WebUI (UI + SearXNG)|scripts/deploy-phase05.sh|Requires Phase 03."
    "6|Loadout Manager (GPU orchestrator)|scripts/deploy-phase06.sh|"
    "7|Training Pipeline (Kohya + Axolotl + JupyterLab)|scripts/deploy-phase07.sh|"
    "8|Agentic Workflows & MCP (n8n + Dify)|scripts/deploy-phase08.sh|n8n owner account created manually after deploy."
    "9|Storage, Vector DB & RAG (MinIO + Qdrant + Postgres + Langfuse)|scripts/deploy-phase09.sh|Requires init-secrets.sh to have been run (docker/.env must exist)."
    "10|Monitoring (Prometheus + Grafana + DCGM)|scripts/deploy-phase10.sh|Grafana admin password: GF_ADMIN_PASSWORD in docker/.env (init-secrets.sh)."
    "11|Code Generation (OpenHands + Continue.dev)|scripts/deploy-phase11.sh|Requires Phase 03 (vllm-4gpu serving qwen3.8-27b)."
    "12|Voice I/O (Whisper STT + Piper TTS)|scripts/deploy-phase12.sh|First start downloads whisper-large-v3 (~1.5GB). Allow 2-5 min."
    "13|Security Hardening (Authentik + UFW)|scripts/deploy-phase13.sh|Requires docker/.env (init-secrets.sh). Creates /data/authentik and deploys Caddy."
    "14|Operations Runbook (systemd auto-start + backup)|scripts/setup-systemd-service.sh|Requires sudo. Installs systemd units and timers."
)

# ── Validate scripts ──────────────────────────────────────────────────────────
declare -A VALIDATE_SCRIPTS=(
    [3]="scripts/validate-phase03.sh"
    [4]="scripts/validate-phase04.sh"
    [5]="scripts/validate-phase05.sh"
    [6]="scripts/validate-phase06.sh"
    [7]="scripts/validate-phase07.sh"
    [8]="scripts/validate-phase08.sh"
    [9]="scripts/validate-phase09.sh"
    [10]="scripts/validate-phase10.sh"
    [11]="scripts/validate-phase11.sh"
    [12]="scripts/validate-phase12.sh"
    [13]="scripts/validate-phase13.sh"
)

# ── Helpers ───────────────────────────────────────────────────────────────────
log()      { echo -e "${GREEN}[$(date +%H:%M:%S)]${NC} $*"; }
warn()     { echo -e "${YELLOW}[WARN]${NC} $*"; }
err()      { echo -e "${RED}[ERROR]${NC} $*" >&2; }
phase_hdr(){ echo -e "\n${BLUE}━━━ Phase $1 — $2 ━━━${NC}"; }

# ── Pre-flight ────────────────────────────────────────────────────────────────
cd "$REPO_ROOT"

echo -e "${BLUE}=== AI Workstation Deployment ===${NC}"
echo "Repo root:    $REPO_ROOT"
echo "Phase range:  $FROM_PHASE – $TO_PHASE"
[[ "$VALIDATE" == true ]]  && echo "Validation:   enabled"
[[ "$DRY_RUN"  == true ]]  && echo -e "${YELLOW}Mode:         DRY RUN${NC}"
echo ""

if [[ "$DRY_RUN" == false ]] && ! docker info &>/dev/null; then
    err "Docker is not running. Start Docker first."
    exit 1
fi

# ── Check secrets are initialised ────────────────────────────────────────────
if [[ ! -f "$REPO_ROOT/docker/.env" ]] && [[ "$DRY_RUN" == false ]]; then
    err "docker/.env not found — secrets not initialised."
    err "Run:  bash scripts/init-secrets.sh"
    exit 1
fi

# A write of docker/.env that did not finish: no phase may apply a cut-short file.
# (env_file_complete: lib/env-file.sh, sourced by workstation-host.sh)
if [[ "$DRY_RUN" == false ]]; then
    env_file_complete "$REPO_ROOT/docker/.env" || exit 1
fi

# ── Check /data/ directories exist ───────────────────────────────────────────
if [[ ! -d /data/models/vllm ]] && [[ "$DRY_RUN" == false ]]; then
    err "/data/models/vllm not found. Run:  sudo bash scripts/setup-storage.sh"
    exit 1
fi

# ── Bootstrap shared network ──────────────────────────────────────────────────
# All compose files expect a network named ai-workstation. Create it upfront so
# every phase joins the same network from the first run. If any container
# of this project is still attached to docker_default from an earlier deployment,
# migrate it now.
if [[ "$DRY_RUN" == false ]]; then
    if ! docker network inspect ai-workstation &>/dev/null; then
        log "Creating ai-workstation network..."
        docker network create ai-workstation
    fi
    # Stopped containers too, which `docker network inspect` does not list.
    if ! LEGACY=$(docker ps -aq --filter network=docker_default); then
        warn "Could not look for containers on docker_default (see above); run scripts/migrate-network.sh --check later."
    elif [[ -n "$LEGACY" ]]; then
        warn "Containers on docker_default detected — moving this project's to ai-workstation..."
        bash "$REPO_ROOT/scripts/migrate-network.sh" \
            || warn "Not every container was migrated (see above); run scripts/migrate-network.sh again later."
    fi
fi

RUNNING=""      # the phase being worked on
STOPPED_AT=""   # the failed phase the run stopped at

# resume_hint <phase the run stopped at>: what did not run, and the command to go on.
resume_hint() {
    local entry n from=$1 rest=() cmd="bash scripts/deploy-all.sh"
    # a phase that failed earlier and was passed over has to run again too
    [[ ${#FAILED_PHASES[@]} -eq 0 ]] || from=${FAILED_PHASES[0]%% *}
    for entry in "${PHASES[@]}"; do
        n=${entry%%|*}
        if (( n > $1 && n <= TO_PHASE )); then rest+=("$n"); fi
    done
    if (( from == TO_PHASE )); then
        cmd+=" --phase $from"
    else
        cmd+=" --from $from"
        (( TO_PHASE == 14 )) || cmd+=" --to $TO_PHASE"
    fi
    [[ "$VALIDATE" != true ]]   || cmd+=" --validate"
    [[ "$KEEP_GOING" != true ]] || cmd+=" --keep-going"
    [[ ${#rest[@]} -eq 0 ]] || echo "  Not run: phase ${rest[*]}"
    echo "  To go on: $cmd"
}

# Also on Ctrl-C or a closed terminal: bash runs the EXIT trap before it dies of
# the signal. No signal is trapped, so the exit status is what it was.
# shellcheck disable=SC2329  # run by the EXIT trap
on_exit() {
    set +e
    [[ "$DEPLOY_WARNINGS_FILE" == /dev/null ]] || rm -f "$DEPLOY_WARNINGS_FILE"
    [[ -n "$RUNNING" ]] || return 0
    echo "" >&2
    err "Stopped during phase $RUNNING."
    resume_hint "$RUNNING" >&2
}

# Phase scripts note here what they carried on from (lib/phase-warnings.sh).
if [[ "$DRY_RUN" == false ]]; then
    if ! DEPLOY_WARNINGS_FILE=$(mktemp); then
        warn "mktemp failed: the summary will not repeat the phases' warnings"
        DEPLOY_WARNINGS_FILE=/dev/null
    fi
    export DEPLOY_WARNINGS_FILE
    trap on_exit EXIT
fi

note_phase_warnings() {
    local line
    while read -r line; do PHASE_WARNINGS+=("Phase $num: $line"); done < "$DEPLOY_WARNINGS_FILE"
}

# ── Main loop ─────────────────────────────────────────────────────────────────
for entry in "${PHASES[@]}"; do
    IFS='|' read -r num name script notes <<< "$entry"

    # Range check
    (( num < FROM_PHASE || num > TO_PHASE )) && continue

    phase_hdr "$num" "$name"

    # Notes / pre-flight message
    if [[ -n "$notes" ]]; then
        warn "$notes"
        echo ""
    fi

    # Dry run — just list
    if [[ "$DRY_RUN" == true ]]; then
        echo "  Would run: bash $script"
        if [[ "$VALIDATE" == true ]]; then
            if [[ -n "${VALIDATE_SCRIPTS[$num]:-}" ]]; then
                echo "  Would validate: bash ${VALIDATE_SCRIPTS[$num]}"
            else
                echo "  No validation script for this phase"
            fi
        fi
        continue
    fi

    # Script existence check
    if [[ ! -f "$REPO_ROOT/$script" ]]; then
        err "Script not found: $script — skipping phase $num"
        SKIPPED_PHASES+=("$num")
        continue
    fi

    # Phase 14 requires sudo for systemd unit installation
    SUDO_PREFIX=""
    if [[ "$num" -eq 14 ]]; then
        if ! sudo -n true 2>/dev/null; then
            warn "Phase 14 needs sudo. Enter password when prompted."
        fi
        SUDO_PREFIX="sudo"
    fi

    # Execute deploy script
    RUNNING=$num
    START=$(date +%s)
    : > "$DEPLOY_WARNINGS_FILE"
    if $SUDO_PREFIX bash "$REPO_ROOT/$script"; then
        ELAPSED=$(( $(date +%s) - START ))
        log "Phase $num complete (${ELAPSED}s)"
        note_phase_warnings

        # Run validation if requested and validate script exists
        if [[ "$VALIDATE" == true && -n "${VALIDATE_SCRIPTS[$num]:-}" ]]; then
            local_validate="$REPO_ROOT/${VALIDATE_SCRIPTS[$num]}"
            if [[ ! -f "$local_validate" ]]; then
                err "Validation script not found: ${VALIDATE_SCRIPTS[$num]}. Phase $num was not validated"
                NOT_VALIDATED+=("$num")
            else
                echo ""
                echo "  Running validation..."
                if bash "$local_validate"; then
                    log "Phase $num validation passed"
                else
                    warn "Phase $num validation reported failures — continuing (listed in the summary)"
                    VALIDATION_FAILED+=("$num")
                fi
            fi
        elif [[ "$VALIDATE" == true ]]; then
            log "Phase $num has no validation script"
        fi
    else
        EXIT_CODE=$?
        err "Phase $num FAILED (exit $EXIT_CODE)"
        FAILED_PHASES+=("$num ($name)")
        note_phase_warnings
        echo ""
        if [[ "$KEEP_GOING" == true ]]; then
            warn "--keep-going: continuing with the next phase"
            continue
        fi
        CONTINUE=n
        if [[ -t 0 ]]; then
            read -rp "Phase $num failed. Continue to next phase? [y/N] " CONTINUE || CONTINUE=n
        else
            warn "No terminal to ask; stopping (use --keep-going to continue past failures)"
        fi
        [[ "${CONTINUE,,}" != "y" ]] && { STOPPED_AT=$num; break; }
    fi
done
RUNNING=""

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo -e "${BLUE}━━━ Deployment Summary ━━━${NC}"
echo ""

if [[ ${#FAILED_PHASES[@]} -eq 0 && ${#SKIPPED_PHASES[@]} -eq 0 && ${#VALIDATION_FAILED[@]} -eq 0 && ${#NOT_VALIDATED[@]} -eq 0 ]]; then
    if [[ "${DEPLOY_WARNINGS_FILE:-}" == /dev/null ]]; then
        echo -e "${YELLOW}⚠ All phases completed; their warnings were not collected, read the output above${NC}"
    elif [[ ${#PHASE_WARNINGS[@]} -eq 0 ]]; then
        echo -e "${GREEN}✓ All phases completed successfully${NC}"
    else
        echo -e "${YELLOW}⚠ All phases completed, some with warnings${NC}"
    fi
elif [[ ${#FAILED_PHASES[@]} -eq 0 ]]; then
    echo -e "${YELLOW}⚠ Completed, but some phases were skipped, failed validation or were not validated${NC}"
    [[ ${#SKIPPED_PHASES[@]} -gt 0 ]] && echo "  Skipped: ${SKIPPED_PHASES[*]}"
    [[ ${#VALIDATION_FAILED[@]} -gt 0 ]] && echo "  Validation failed: phase ${VALIDATION_FAILED[*]}"
else
    echo -e "${RED}✗ Completed with failures${NC}"
    for f in "${FAILED_PHASES[@]}"; do
        echo "  Failed: Phase $f"
    done
    [[ ${#SKIPPED_PHASES[@]} -gt 0 ]] && echo "  Skipped: ${SKIPPED_PHASES[*]}"
    [[ ${#VALIDATION_FAILED[@]} -gt 0 ]] && echo "  Validation failed: phase ${VALIDATION_FAILED[*]}"
fi
if [[ ${#PHASE_WARNINGS[@]} -gt 0 ]]; then
    warn "Warnings (see the phase's output above):"
    printf '  %s\n' "${PHASE_WARNINGS[@]}"
fi
if [[ ${#SKIPPED_PHASES[@]} -gt 0 ]]; then
    err "Not deployed, deploy script missing: phase ${SKIPPED_PHASES[*]}. Restore the file (see git status) and run it with --phase."
fi
if [[ ${#NOT_VALIDATED[@]} -gt 0 ]]; then
    err "Deployed but not validated, validation script missing: phase ${NOT_VALIDATED[*]}. Restore the file (see git status) and run it."
fi

echo ""
# No addresses after a failed phase: the list would read as if all of them were up.
if [[ ${#FAILED_PHASES[@]} -eq 0 ]]; then
    echo "Service URLs (if all phases deployed):"
    # url <phase> <line>: not for a phase this run skipped (its script is missing)
    url() { [[ " ${SKIPPED_PHASES[*]:-} " == *" $1 "* ]] || echo "  $2"; }
    url 5  "Open WebUI:     http://${WORKSTATION_HOST}:3000"
    url 10 "Grafana:        https://ai.local/grafana/ (port 3001 is loopback only)"
    url 8  "n8n:            https://ai.local/n8n/ (port 5678 is loopback only)"
    url 13 "Authentik:      http://${WORKSTATION_HOST}:9080/if/flow/initial-setup/"
    url 6  "Loadout Status: http://${WORKSTATION_HOST}:8800/status"
    service_disabled openhands || url 11 "OpenHands:      https://openhands.ai.local (port 3003 is loopback only)"
    echo ""
elif [[ -n "$STOPPED_AT" ]]; then
    resume_hint "$STOPPED_AT"
    echo ""
fi
echo "Run full health check:"
echo "  bash scripts/healthcheck.sh"
echo ""

[[ ${#FAILED_PHASES[@]} -gt 0 || ${#SKIPPED_PHASES[@]} -gt 0 || ${#VALIDATION_FAILED[@]} -gt 0 || ${#NOT_VALIDATED[@]} -gt 0 ]] && exit 1
exit 0
