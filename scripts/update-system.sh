#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 14 — Operations Runbook: Update System Script
# Manages NVIDIA driver, Docker image, and model updates
# Usage: bash scripts/update-system.sh [driver|images|model-add] [args]

# No -e: the commands check their own failures.
set -u

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log_step() { echo -e "${GREEN}[$(date +%H:%M:%S)]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }

COMMAND="${1:-help}"

# Paths come from the repo root, not the caller's cwd (#169).
REPO_ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"
# shellcheck source=lib/nvidia-driver.sh
source "$REPO_ROOT/scripts/lib/nvidia-driver.sh"
# How nvidia_choose_package's messages spell the override here.
NV_HINT_OPEN=--open
NV_HINT_PROPRIETARY=--proprietary

# Every compose stack, in start order. Shared by `images` and `check`.
COMPOSE_FILES=(
    "docker/compose.storage.yml"
    "docker/compose.monitoring.yml"
    "docker/compose.auth.yml"
    "docker/compose.caddy.yml"
    "docker/compose.loadout.yml"
    "docker/compose.inference.yml"
    "docker/compose.training.yml"
    "docker/compose.studio.yml"
    "docker/compose.webui.yml"
    "docker/compose.agentic.yml"
    "docker/compose.codegen.yml"
    "docker/compose.voice.yml"
)

# Show usage
show_usage() {
    cat <<EOF
${BLUE}Phase 14 — Update System Manager${NC}

${YELLOW}Usage:${NC}
  bash scripts/update-system.sh <command> [args]

${YELLOW}Commands:${NC}
  driver [VERSION] [--open|--proprietary] [--dry-run] [--force]
                         Update NVIDIA driver (e.g., 595, 580, or latest; 580 minimum).
                         Keeps the installed kernel module flavour (open or proprietary)
                         unless --open / --proprietary says otherwise; Blackwell and newer
                         GPUs need open. --dry-run prints the package and changes nothing.
                         Aborts before installing if GPU services cannot be confirmed stopped
  images [--all-profiles] [FILE]
                         Pull images for the active loadout's services plus the
                         non-GPU defaults (all stacks, or one compose FILE).
                         --all-profiles pulls every image, GPU ones included.
                         Removes no old images: Roll back in the UI needs them
  model-add <REPO> [NAME]  Download a Hugging Face model for vLLM
  model-remove <NAME> [--force]
                         Remove a vLLM model directory. Refuses if it is in use (a name
                         with spaces needs --force while containers run), or if you may not
                         delete all of it (files of root after a web download): nothing is
                         deleted then, and for a plain path the sudo command is printed
  check                  Check for available updates (driver, and images of every stack)
  help                   Show this message

${YELLOW}Examples:${NC}
  bash scripts/update-system.sh driver latest
  bash scripts/update-system.sh driver 595 --dry-run
  bash scripts/update-system.sh images
  bash scripts/update-system.sh images --all-profiles
  bash scripts/update-system.sh images compose.inference.yml
  bash scripts/update-system.sh model-add Qwen/Qwen3.8-27B-FP8 qwen3.8-27b-fp8
  bash scripts/update-system.sh check

EOF
}

# apt_upgradable: the names of the packages apt can upgrade, one per line. Fails, with
# apt's message on stderr, when apt does: an empty answer must not look like "no update".
apt_upgradable() {
    local out err
    err=$(mktemp) || return 1
    if ! out=$(apt list --upgradable 2> "$err"); then
        sed 's/^/  /' "$err" >&2
        rm -f "$err"
        return 1
    fi
    rm -f "$err"
    cut -d/ -f1 <<< "$out"
}

# apt_list_age: whole days since `apt update` last worked (the stamp Ubuntu writes then,
# also when only some of the sources answered), else since the list folder last changed;
# fails when neither is known.
APT_STATE_DIR="${APT_STATE_DIR:-/var/lib/apt}"
apt_list_age() {
    local at
    at=$(stat -c %Y "$APT_STATE_DIR/periodic/update-success-stamp" 2>/dev/null) \
        || at=$(stat -c %Y "$APT_STATE_DIR/lists" 2>/dev/null) || return 1
    echo $(( ($(date +%s) - at) / 86400 ))
}

# Check for available updates
cmd_check() {
    local failed=0
    echo -e "${BLUE}=== Checking for Updates ===${NC}"
    echo ""
    
    # NVIDIA driver
    echo -e "${BLUE}NVIDIA Driver:${NC}"
    if command -v nvidia-smi &>/dev/null; then
        # its error text goes to stdout, so the exit code decides
        if current=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null); then
            echo "  Current: $(head -n 1 <<< "$current")"
        else
            echo -e "  Current: ${RED}unknown, nvidia-smi gives an error${NC}"
        fi

        if [ -f /etc/os-release ]; then
            . /etc/os-release
            if [ "${ID:-}" = "ubuntu" ]; then   # ID is optional in os-release
                local upgradable age
                if ! upgradable=$(apt_upgradable); then
                    log_error "Driver update check failed: apt could not list the upgrades"
                    failed=1
                else
                    available=$(grep nvidia-driver <<< "$upgradable" | head -n 1)
                    age=$(apt_list_age) || age=""
                    if [ -n "$available" ]; then
                        echo "  Available: $available"
                    elif [ -z "$age" ]; then
                        log_warn "  No newer driver in apt's list, but its age is unknown. Run: sudo apt update"
                    elif [ "$age" -gt 7 ]; then
                        log_warn "  No newer driver in apt's list, but that list is $age days old. Run: sudo apt update"
                    else
                        echo -e "  Status: ${GREEN}Up to date${NC} (apt's list is $age days old)"
                    fi
                fi
            fi
        fi
    else
        echo -e "  ${RED}nvidia-smi not available${NC}"
    fi
    
    # Docker images
    echo ""
    echo -e "${BLUE}Docker Images:${NC}"
    log_step "Checking for image updates (this may take a minute)..."
    
    # Pull latest manifests without pulling the images. A compose/registry error
    # is shown (not hidden) and makes the command exit non-zero (#181).
    # Every stack is checked (#188). Their GPU services sit behind compose
    # profiles, so each file is run with --profile '*': a plain dry-run of
    # compose.inference.yml covered nothing. A dry run only reads manifests, so
    # the GPU images are not downloaded. One failing stack does not stop the rest.
    local compose_file pull_out
    for compose_file in "${COMPOSE_FILES[@]}"; do
        if [ ! -f "$REPO_ROOT/$compose_file" ]; then
            log_warn "  $compose_file not found, skipping"
            continue
        fi
        echo "  $compose_file"
        # --ignore-buildable: locally built images (minio) have nothing to pull
        if pull_out=$(docker compose -f "$REPO_ROOT/$compose_file" --profile '*' pull --dry-run --ignore-buildable 2>&1); then
            grep -E "^Pulling|Image|already|up to date" <<< "$pull_out" \
                || echo "  (no image status reported for $compose_file)"
        else
            log_error "Image update check failed for $compose_file (docker compose pull --dry-run):"
            sed 's/^/  /' <<< "$pull_out" >&2
            log_error "Is the Docker daemon running and the registry reachable?"
            failed=1
        fi
    done
    
    # Python packages
    echo ""
    echo -e "${BLUE}Python Packages:${NC}"
    if [ -f "$REPO_ROOT/requirements.txt" ]; then
        log_step "Checking pip packages..."
        pip list --outdated 2>/dev/null | head -10 || echo "  (pip not available or no updates)"
    fi

    [ "$failed" = 0 ] || { log_error "Update check incomplete: see the errors above"; return 1; }
}

# Update NVIDIA driver.
# Usage: driver [VERSION] [--open|--proprietary] [--dry-run] [--force]
# The installed module flavour is kept unless an option names one, and the
# proprietary flavour is refused while a GPU needs the open modules.
# The driver is installed and the machine rebooted only after every GPU service
# is confirmed stopped: the loadout-manager /stop answered 2xx (or is not
# running at all), `compose down` succeeded for every stack that can hold a GPU
# (inference, training, studio, voice), and nvidia-smi lists no compute process.
# Otherwise it aborts before `apt`; --force goes on anyway (the reboot ends the
# stragglers, but a driver install under a busy GPU can fail or wedge).
cmd_driver() {
    local version="latest" force=0 dry_run=0 want="" arg
    for arg in "$@"; do
        case "$arg" in
            --force) force=1 ;;
            --dry-run) dry_run=1 ;;
            --open|--proprietary)
                if [ -n "$want" ] && [ "$want" != "${arg#--}" ]; then
                    log_error "--open and --proprietary exclude each other"
                    return 1
                fi
                want=${arg#--} ;;
            -*) log_error "Unknown option for driver: $arg"; return 1 ;;
            "") ;;
            *) version="$arg" ;;
        esac
    done

    echo -e "${BLUE}=== NVIDIA Driver Update ===${NC}"

    nvidia_detect_installed || return 1
    nvidia_scan_gpus
    log_step "Installed driver flavour: ${NV_FLAVOUR:-none found}${NV_SOURCE:+ ($NV_SOURCE)}"

    local listed=""
    if [ "$version" = "latest" ]; then
        log_step "Finding latest NVIDIA driver..."
        # apt's lines end in "[upgradable from: ...]"; the package name is what
        # precedes the first "/" (#407). Only the branch is taken from it (and,
        # with nothing installed to go by, the variant). Several listed: the highest.
        if ! listed=$(apt_upgradable); then
            log_error "Cannot tell the latest driver: apt could not list the upgrades"
            return 1
        fi
        listed=$(grep -E '^nvidia-driver-[0-9]+(-server)?(-open)?$' <<< "$listed" | LC_ALL=C sort -t- -k3,3n | tail -n 1)
        if [ -n "$listed" ]; then
            version=${listed#nvidia-driver-}
            version=${version%%-*}
        elif [ -n "$want" ] && [ "$want" != "$NV_FLAVOUR" ]; then
            # Nothing newer, but a flavour change was asked for: same branch.
            if [ -z "$NV_BRANCH" ]; then
                log_error "Cannot tell the installed driver branch; give it: driver <VERSION> --$want"
                return 1
            fi
            version=$NV_BRANCH
        else
            log_warn "Already on latest driver (as of the last 'sudo apt update')"
            if [ "$NV_FLAVOUR" = proprietary ] && [ ${#NV_OPEN_ONLY_GPUS[@]} -gt 0 ]; then
                log_warn "But a GPU here needs the open kernel modules (${NV_OPEN_ONLY_GPUS[*]}): run driver latest --open"
            fi
            return 0
        fi
    fi
    
    # vLLM's pinned image is built on CUDA 13.0, which needs driver >= 580.
    if [[ ! "$version" =~ ^[0-9]+$ ]] || (( version < 580 )); then
        log_error "Driver version must be a branch number >= 580 (got '$version'); vLLM needs CUDA 13.0"
        return 1
    fi

    nvidia_choose_package "$version" "$want" "$listed" || return 1
    local package=$NV_PACKAGE

    if [ "$dry_run" = 1 ]; then
        log_step "Package that would be installed: $package"
        log_step "Dry run, nothing changed. Without --dry-run: back up the volumes, stop the loadout and GPU stacks,"
        log_step "run 'sudo apt update' and 'sudo apt install -y $package', then reboot."
        return 0
    fi

    log_warn "This will install $package, stop all GPU services and reboot the system"
    echo -n "Continue? (yes/no): "
    local confirm=""   # stays empty, so "no", when stdin cannot be read
    read -r confirm
    if [ "$confirm" != "yes" ]; then
        log_step "Cancelled"
        return 0
    fi
    
    # Backup first
    log_step "Creating backup before driver update..."
    # Output goes to a log, not /dev/null: on failure its tail says why (#291).
    local backup_log
    backup_log=$(mktemp "${TMPDIR:-/tmp}/update-system-backup.XXXXXX.log")
    if ! bash "$REPO_ROOT/scripts/backup.sh" volumes > "$backup_log" 2>&1; then
        log_error "Backup failed (aborting; nothing was stopped or installed). Last lines of its output:"
        tail -n 20 "$backup_log" | sed 's/^/    /' >&2
        log_error "Full log: $backup_log"
        return 1
    fi
    rm -f "$backup_log"
    
    # Stop GPU workloads. Everything that cannot be confirmed stopped is listed
    # in $not_stopped and decides whether the driver install goes ahead.
    local not_stopped=() rc stack
    log_step "Stopping GPU workloads..."
    loadout_load_api_key
    # /stop clears the active loadout: record it first, so start-all.sh can
    # activate it again after the reboot (#406).
    local resume="" resume_saved=1
    if loadout_read_state; then
        loadout_resume_save || resume_saved=0
        resume="$LOADOUT_ACTIVE_PROFILE"
        [ -n "$resume" ] || resume=$(loadout_resume_profile)
        [ "$resume" != idle ] || resume=""
    else
        log_warn "Cannot read the active loadout (manager down, no state file): note it yourself"
    fi
    if [ -n "$resume" ]; then
        log_step "Active loadout: $resume"
        if [ "$resume_saved" = 1 ]; then
            log_step "start-all.sh activates it again (after the reboot, or if this update aborts)."
        else
            log_warn "Could not record it in $(loadout_resume_file). Re-activate it yourself:"
            log_warn "  curl -X POST $LOADOUT_API/activate/$resume"
        fi
    fi
    rc=0
    loadout_stop "?keep_resume=true" || rc=$?   # not the operator's Stop (#406)
    case "$rc" in
        0) ;;
        2) log_warn "Loadout Manager not reachable; relying on compose down and the GPU process check" ;;
        *) not_stopped+=("loadout-manager POST /stop failed (see above)") ;;
    esac
    sleep 5
    
    # --profile '*' reaches the services behind profiles (vLLM, Kohya, ComfyUI,
    # whisper ...), which a plain `down` leaves running. Studio and voice hold
    # GPUs too (ComfyUI, InvokeAI, whisper), not just inference and training.
    log_step "Stopping GPU stacks..."
    for stack in inference training studio voice; do
        [ -f "$REPO_ROOT/docker/compose.$stack.yml" ] || continue
        docker compose -f "$REPO_ROOT/docker/compose.$stack.yml" --profile '*' down \
            || not_stopped+=("compose.$stack.yml: down failed (see above)")
    done
    sleep 3

    # Last check: no process may still hold a GPU. Skipped (with a note) when
    # nvidia-smi itself cannot answer, e.g. the driver is already broken.
    local apps
    if apps=$(nvidia-smi --query-compute-apps=pid,process_name --format=csv,noheader 2>/dev/null); then
        [ -z "$apps" ] || not_stopped+=("GPU compute processes still running: $(echo "$apps" | tr '\n' ';')")
    else
        log_warn "nvidia-smi cannot be queried; not verifying that the GPUs are free"
    fi

    if [ ${#not_stopped[@]} -gt 0 ]; then
        log_error "GPU services could not be confirmed stopped:"
        printf '  - %s\n' "${not_stopped[@]}" >&2
        if [ "$force" != 1 ]; then
            log_error "Aborting before installing the driver; nothing was installed and the machine was not rebooted."
            log_error "Fix the above and re-run, or re-run with --force to install anyway."
            return 1
        fi
        log_warn "--force: installing the driver although GPU services may still be running"
    fi
    
    # Update driver
    log_step "Updating NVIDIA driver to version $version ($package)..."
    sudo apt update
    sudo apt install -y "$package" || {
        log_error "Driver installation failed"
        return 1
    }
    
    log_step "Driver updated. System will reboot in 30 seconds (Ctrl-C to cancel)..."
    log_step "After reboot, run: bash scripts/start-all.sh"
    [ -z "$resume" ] || log_step "Loadout to be restored: $resume"
    sleep 30
    
    sudo reboot
}

# Update Docker images.
# GPU services sit behind compose profiles (#156), so a plain `pull` skips them.
# Default: pull the non-GPU services of each file (no profile) plus the services
# the active loadout is running (from the loadout-manager, by name; naming a
# profiled service enables its profile). --all-profiles pulls everything.
# --ignore-buildable: images built here (minio, the MCP servers) are in no registry,
# and pulling them would fail; update.sh builds those.
cmd_images() {
    local all_profiles=0 target="" arg
    for arg in "$@"; do
        case "$arg" in
            --all-profiles) all_profiles=1 ;;
            -*) log_error "Unknown option for images: $arg"; return 1 ;;
            "") ;;
            *)
                if [ -n "$target" ]; then log_error "images takes one FILE, not '$target' and '$arg'"; return 1; fi
                target="$arg" ;;
        esac
    done

    echo -e "${BLUE}=== Docker Image Update ===${NC}"

    # Determine which compose files to update
    local files=()
    if [ -z "$target" ] || [ "$target" = "all" ]; then
        files=("${COMPOSE_FILES[@]}")
    else
        target=${target#docker/}
        files=("docker/$target")
        if [ ! -f "$REPO_ROOT/docker/$target" ]; then
            log_error "No compose file docker/$target. Choose one of:"
            printf '  %s\n' "${COMPOSE_FILES[@]#docker/}" >&2
            return 1
        fi
    fi

    local active=""
    if [ "$all_profiles" = 1 ]; then
        log_step "--all-profiles: pulling every service, GPU images included"
    elif loadout_read_state; then
        active="$LOADOUT_RUNNING_SERVICES"
        log_step "Active loadout: ${LOADOUT_ACTIVE_PROFILE:-none} (from $LOADOUT_SOURCE); services: ${active:-none}"
        if [ "$LOADOUT_SWITCHING" = "true" ]; then
            log_warn "Loadout Manager is mid-switch; the service list may be incomplete"
        fi
    else
        log_warn "Cannot read the active loadout (manager down, no state file): pulling non-GPU services only"
        log_warn "Use --all-profiles to pull the GPU images as well"
    fi

    # Pull latest images
    log_step "Pulling latest images..."
    local failed=()
    local file path defaults all_names svcs svc found_active=""
    for file in "${files[@]}"; do
        path="$REPO_ROOT/$file"
        if [ ! -f "$path" ]; then
            log_warn "  $file not found, skipping"
            continue
        fi
        if [ "$all_profiles" = 1 ]; then
            log_step "  Updating all services from $file..."
            docker compose -f "$path" --profile '*' pull --ignore-buildable || failed+=("$file")
            continue
        fi
        if ! defaults=$(docker compose -f "$path" config --services); then
            log_error "  $file: could not list services"
            failed+=("$file")
            continue
        fi
        all_names=$(docker compose -f "$path" --profile '*' config --services) || all_names=""
        svcs=()
        for svc in $defaults; do svcs+=("$svc"); done
        for svc in $active; do
            case $'\n'"$all_names"$'\n' in *$'\n'"$svc"$'\n'*) found_active="$found_active $svc" ;; esac
            case " ${svcs[*]-} " in *" $svc "*) continue ;; esac
            case $'\n'"$all_names"$'\n' in *$'\n'"$svc"$'\n'*) svcs+=("$svc") ;; esac
        done
        if [ ${#svcs[@]} -eq 0 ]; then
            log_step "  $file: nothing to pull (only inactive GPU services)"
            continue
        fi
        log_step "  Updating from $file: ${svcs[*]}"
        docker compose -f "$path" pull --ignore-buildable "${svcs[@]}" || failed+=("$file")
    done
    if [ ${#failed[@]} -gt 0 ]; then
        log_error "Pull failed for: ${failed[*]}"
    fi
    # A loadout service that no compose file defines was skipped above; say so
    # (only when every compose file was searched, i.e. not for `images FILE`).
    if [ "$all_profiles" != 1 ] && { [ -z "$target" ] || [ "$target" = "all" ]; }; then
        for svc in $active; do
            case " $found_active " in *" $svc "*) ;; *)
                log_warn "Loadout service '$svc' is not defined in any compose file: its image was NOT pulled"
                ;;
            esac
        done
    fi

    log_step "Images pulled. Running containers keep their old image until recreated:"
    echo "  GPU services (vLLM, training, studio): re-activate the loadout (reloads its models)"
    echo "    curl -X POST http://localhost:8800/activate/<active-profile>"
    echo "  Other stacks: docker compose -f docker/compose.<stack>.yml up -d <service>"
    echo "    (before recreating compose.agentic.yml or compose.webui.yml on a host set up before #138:"
    echo "     bash scripts/init-secrets.sh --ensure-mcp-token; the MCP servers need MCP_AUTH_TOKEN)"
    echo "  (a bare \`up -d\` on compose.inference.yml starts nothing: its services are profiled)"
    
    # Not removed here: an update leaves the previous image without a tag, and Roll back
    # in the UI (loadout-manager api/stack.py) needs exactly that image.
    local untagged
    if untagged=$(docker images -f dangling=true -q) && [ -n "$untagged" ]; then
        log_step "Old images without a tag, kept because Roll back in the UI may need them: $(sort -u <<< "$untagged" | wc -l)"
        echo "  When you are sure you will not roll back, free the space with: docker image prune"
    fi
    [ ${#failed[@]} -eq 0 ] || return 1
}

# Add a vLLM model: download a Hugging Face repo into /data/models/vllm/<name>.
# Serving it means pointing a slot at it (loadout manager Models page, or
# ln -sfn <name> /data/models/vllm/{current,current-b,large}) and restarting
# that vLLM service.
VLLM_MODELS="${VLLM_MODELS:-/data/models/vllm}"
cmd_model_add() {
    local repo="${1:-}"
    local name="${2:-}"

    if [ -z "$repo" ] || [[ "$repo" != */* ]]; then
        log_error "Hugging Face repo required: bash scripts/update-system.sh model-add <org/repo> [local-name]"
        exit 1
    fi
    name="${name:-$(basename "$repo" | tr '[:upper:]' '[:lower:]')}"
    if [[ "$name" == */* || "$name" == .* ]]; then
        log_error "Invalid local name: $name"
        exit 1
    fi

    echo -e "${BLUE}=== Adding Model: $repo -> $VLLM_MODELS/$name ===${NC}"
    if ! command -v huggingface-cli &>/dev/null; then
        # A venv, not pip3 into the system Python (PEP 668 refuses that, #291).
        # shellcheck source=lib/hf-hub.sh
        source "$REPO_ROOT/scripts/lib/hf-hub.sh"
        ensure_hf_hub || { log_error "could not set up huggingface_hub (see above)"; return 1; }
    fi

    log_step "Downloading $repo (this may take a while)..."
    if huggingface-cli download "$repo" --local-dir "$VLLM_MODELS/$name" --exclude '*.gguf'; then
        log_step "${GREEN}✓${NC} Model '$repo' is in $VLLM_MODELS/$name"
        log_step "Serve it by pointing a slot at it, e.g.: ln -sfn $name $VLLM_MODELS/current"
    else
        log_error "Failed to download: $repo"
        return 1
    fi
}

# Collect what is using the model directory $1 (absolute path). Fills:
#   MODEL_USERS_DEFINITE  a symlink points at it, or a running container mounts/serves it
#   MODEL_USERS_UNSURE    could not rule it out (docker unreachable, or a vLLM server
#                         that mounts a parent dir and whose args name no model);
#                         needs --force
find_model_users() {
    local target
    target=$(readlink -f "$1")
    MODEL_USERS_DEFINITE=()
    MODEL_USERS_UNSURE=()

    local link resolved
    while IFS= read -r link; do
        resolved=$(readlink -f "$link")
        if [[ "$resolved" == "$target" || "$resolved" == "$target"/* ]]; then
            MODEL_USERS_DEFINITE+=("symlink $link -> $(readlink "$link")")
        fi
    done < <(find -H "$VLLM_MODELS" -maxdepth 1 -type l 2>/dev/null)   # -H: may be a link

    local ids
    if ! command -v docker >/dev/null 2>&1 || ! ids=$(docker ps -q 2>/dev/null); then
        MODEL_USERS_UNSURE+=("cannot query docker, so running containers are unknown")
        return 0
    fi
    # the inspect line below is split at spaces and at "|": a path holding one is not found
    if [[ -n "$ids" && "$1$target" == *[[:space:]\|]* ]]; then
        MODEL_USERS_UNSURE+=("cannot tell for a name with spaces or '|' whether a running container uses it")
    fi
    local id line cname image mounts args m src dst tok host resolved_arg hit is_vllm names_model
    for id in $ids; do
        if ! line=$(docker inspect --format '{{.Name}}|{{.Config.Image}}|{{range .Mounts}}{{.Source}}:{{.Destination}} {{end}}|{{range .Args}}{{.}} {{end}}' "$id" 2>/dev/null); then
            MODEL_USERS_UNSURE+=("container $id: docker inspect failed")
            continue
        fi
        IFS='|' read -r cname image mounts args <<<"$line"
        cname=${cname#/}
        # A vLLM server is what could be serving the model. Other containers
        # (the loadout-manager mounts all of /data/models, for the Models tab)
        # only matter when they mount the model itself or name it in their args.
        is_vllm=0
        [[ "${cname,,}" == *vllm* || "${image,,}" == *vllm* ]] && is_vllm=1
        for m in $mounts; do
            src=$(readlink -m "${m%:*}")
            dst=${m##*:}
            if [[ "$src" == "$target" || "$src" == "$target"/* ]]; then
                MODEL_USERS_DEFINITE+=("container $cname mounts $src")
            elif [[ "$target" == "$src"/* ]]; then
                # Parent mount (e.g. /data/models, /data/models/vllm): the args
                # say which subdir is served.
                resolved_arg=0 hit=0 names_model=0
                for tok in $args; do
                    tok=${tok#--model=}
                    [[ "$tok" == --model || "$tok" == */* ]] && names_model=1
                    [[ "$tok" == "$dst"/* ]] || continue
                    resolved_arg=1
                    host=$(readlink -m "$src${tok#"$dst"}")
                    if [[ "$host" == "$target" || "$host" == "$target"/* ]]; then
                        hit=1
                        MODEL_USERS_DEFINITE+=("container $cname serves $tok (mount $src:$dst)")
                    fi
                done
                # Only a vLLM server whose args name no model at all leaves it
                # open that it serves this one (model set by entrypoint or env).
                # A server whose args name some other model, or a container that
                # is not a vLLM server, is not using this model.
                if [ "$is_vllm" -eq 1 ] && [ "$resolved_arg" -eq 0 ] && [ "$names_model" -eq 0 ]; then
                    MODEL_USERS_UNSURE+=("vLLM container $cname mounts parent $src:$dst and its args name no model, so what it serves is unknown")
                fi
            fi
        done
    done
}

# Can the user delete all of the model folder $1 (its real path)? rm deletes what it may
# and fails on the rest, which leaves half a model that still looks like one, so this is
# asked first and only reads. Fills:
#   MODEL_BLOCKED  what the user may not delete from, and why
#   MODEL_MOUNTS   mount points at or inside it (rm would empty what is mounted there)
# Fails, saying why, when it cannot tell.
check_model_removable() {
    local dir=$1 root=${1%/*} uid points point rec hit status=""
    MODEL_BLOCKED=()
    MODEL_MOUNTS=()
    uid=$(id -u) || { log_error "Cannot tell which user this is"; return 1; }

    if [ ! -r "$root" ]; then
        log_error "The models folder cannot be listed, so a slot link in it would go unseen"
        return 1
    fi
    if ! points=$(findmnt -rn -o TARGET); then
        log_error "findmnt failed, so what is mounted is unknown"
        return 1
    fi
    while IFS= read -r point; do
        printf -v point '%b' "$point"   # findmnt -r writes a space as \x20
        [[ "$point" != "$dir" && "$point" != "$dir"/* ]] || MODEL_MOUNTS+=("$point")
    done <<< "$points"

    if [ ! -w "$root" ] || [ ! -x "$root" ]; then
        MODEL_BLOCKED+=("$(printf '%q' "$root") (the models folder): no permission to delete from it")
    elif [ "$uid" -ne 0 ] && [ -k "$root" ]; then
        # one x for each of the two that is another user's
        if ! hit=$(find "$root" "$dir" -maxdepth 0 ! -uid "$uid" -printf x); then
            log_error "Could not see who owns the model folder"
            return 1
        fi
        [ "$hit" != xx ] ||
            MODEL_BLOCKED+=("$(printf '%q' "$dir"): another user's, in a sticky models folder")
    fi

    # One pass over the folders: L cannot be listed, W holds entries that cannot be
    # deleted, S is sticky and another user's. The last record is find's exit status.
    while IFS= read -r -d '' rec; do
        case $rec in
            L*) MODEL_BLOCKED+=("$(printf '%q' "${rec:1}"): no permission to list it") ;;
            W*) MODEL_BLOCKED+=("$(printf '%q' "${rec:1}"): no permission to delete what is in it") ;;
            S*)
                # there, only the owner of an entry may delete it (root: any)
                [ "$uid" -ne 0 ] || continue
                if ! hit=$(find "${rec:1}" -mindepth 1 -maxdepth 1 ! -uid "$uid" -print -quit); then
                    log_error "Could not look through $(printf '%q' "${rec:1}")"
                    return 1
                fi
                [ -z "$hit" ] ||
                    MODEL_BLOCKED+=("$(printf '%q' "${rec:1}"): sticky, and holds another user's files") ;;
            =*) status=${rec:1} ;;
        esac
    done < <(find "$dir" -type d \( \
                 ! -readable -printf 'L%p\0' -prune \
                 -o \( ! -writable -o ! -executable \) ! -empty -printf 'W%p\0' -prune \
                 -o -perm -1000 ! -uid "$uid" -printf 'S%p\0' \)
             printf '=%s\0' "$?")
    if [ "$status" != 0 ]; then
        log_error "Could not look through all of $(printf '%q' "$dir")"
        return 1
    fi
}

# A path that every shell reads the same without quoting, so it may stand in a command
# that is printed to be pasted. %q is not enough: dash reads its $'...' form differently.
plain_path() {
    local LC_ALL=C
    case $1 in *[!A-Za-z0-9._+/-]*) return 1 ;; esac
}

# All that must hold before model $1 (real path $2) is deleted; $3 is 1 with --force.
# Only reads. Says why and exits when something does not hold.
model_remove_checks() {
    local name=$1 dir=$2 force=$3
    find_model_users "$VLLM_MODELS/$name"
    if [ "${#MODEL_USERS_DEFINITE[@]}" -gt 0 ]; then
        log_error "'$name' is in use and cannot be removed (--force does not override this):"
        printf '  - %s\n' "${MODEL_USERS_DEFINITE[@]}" >&2
        log_error "Repoint the slot / stop the container first"
        exit 1
    fi
    if [ "${#MODEL_USERS_UNSURE[@]}" -gt 0 ]; then
        if [ "$force" -ne 1 ]; then
            log_error "Cannot confirm '$name' is unused; refusing:"
            printf '  - %s\n' "${MODEL_USERS_UNSURE[@]}" >&2
            log_error "Re-run with --force once you have checked"
            exit 1
        fi
        log_warn "--force: proceeding although use of '$name' is unconfirmed:"
        printf '  - %s\n' "${MODEL_USERS_UNSURE[@]}"
    fi

    if ! check_model_removable "$dir"; then
        log_error "Cannot confirm that all of this model can be deleted, so nothing was deleted"
        exit 1
    fi
    if [ "${#MODEL_MOUNTS[@]}" -gt 0 ]; then
        log_error "Something is mounted at or in this model folder, so nothing was deleted:"
        printf '  - %q\n' "${MODEL_MOUNTS[@]}" >&2
        log_error "Removing it would empty what is mounted there: unmount it first"
        log_error "No sudo command is given while it is mounted"
        exit 1
    fi
    if [ "${#MODEL_BLOCKED[@]}" -gt 0 ]; then
        log_error "You may not delete all of this model, so nothing was deleted:"
        printf '  - %s\n' "${MODEL_BLOCKED[@]:0:5}" >&2
        [ "${#MODEL_BLOCKED[@]}" -le 5 ] || echo "  - and $((${#MODEL_BLOCKED[@]} - 5)) more" >&2
        # --force got us here: what follows must not read as if use had been ruled out
        [ "${#MODEL_USERS_UNSURE[@]}" -eq 0 ] ||
            log_error "Its use is still unconfirmed (see above): check that before you remove it"
        if plain_path "$dir"; then
            log_error "To remove the whole model with root's rights (e.g. after a web download):"
            printf '  sudo rm -rf -- %s\n' "$dir" >&2
        else
            log_error "The folder's name or path has unusual characters (not only letters, digits"
            log_error "and . _ + -), so no sudo command is printed: rename it, or remove it by hand"
        fi
        exit 1
    fi
}

# Remove a vLLM model directory. Refuses while a symlink points at it or a running
# container mounts/serves it. When that cannot be determined, refuses unless --force.
# Deletes nothing unless all of it can be deleted; never runs sudo itself.
cmd_model_remove() {
    local name="" force=0 arg
    for arg in "$@"; do
        case "$arg" in
            --force) force=1 ;;
            *) [ -z "$name" ] && name="$arg" ;;
        esac
    done

    if [ -z "$name" ] || [[ "$name" == */* || "$name" == .* ]]; then
        log_error "Local model name required: bash scripts/update-system.sh model-remove <name> [--force]"
        log_error "Models: $(ls "$VLLM_MODELS" 2>/dev/null | tr '\n' ' ')"
        exit 1
    fi
    if [ ! -d "$VLLM_MODELS/$name" ] || [ -L "$VLLM_MODELS/$name" ]; then
        log_error "No model directory $VLLM_MODELS/$name"
        exit 1
    fi

    # the real path: what is checked, what rm deletes and what a printed command names
    local real_root dir
    real_root=$(CDPATH='' cd -P -- "$VLLM_MODELS" && pwd -P) || exit 1
    dir="${real_root%/}/$name"
    model_remove_checks "$name" "$dir" "$force"

    echo -e "${BLUE}=== Removing Model: $VLLM_MODELS/$name ===${NC}"
    echo -n "Remove '$name' ($(du -sh "$VLLM_MODELS/$name" 2>/dev/null | cut -f1))? (yes/no): "
    local confirm=""
    read -r confirm
    if [ "$confirm" != "yes" ]; then
        log_step "Cancelled"
        return 0
    fi
    # the question may have waited for hours: look again before anything is deleted
    model_remove_checks "$name" "$dir" "$force"

    if rm -rf -- "${dir:?}"; then
        log_step "${GREEN}✓${NC} Model '$name' removed"
    else
        log_error "Failed to remove model: $name"
        log_error "It is now incomplete: do not serve it, and point no slot at it"
        log_error "Fix what rm reports above, then remove the rest (download it again if you need it):"
        if plain_path "$dir"; then
            local again="bash scripts/update-system.sh model-remove $name"
            [ "$VLLM_MODELS" = /data/models/vllm ] || again="VLLM_MODELS=$real_root $again"
            printf '  %s\n' "$again" >&2
        else
            log_error "run model-remove for this model again"
        fi
        return 1
    fi
}

# Route to appropriate command
case "$COMMAND" in
    driver)
        cmd_driver "${@:2}"
        ;;
    images)
        cmd_images "${@:2}"
        ;;
    model-add)
        cmd_model_add "${2:-}" "${3:-}"   # the local name is optional
        ;;
    model-remove)
        cmd_model_remove "${@:2}"
        ;;
    check)
        cmd_check
        ;;
    help|--help|-h)
        show_usage
        ;;
    *)
        log_error "Unknown command: $COMMAND"
        echo ""
        show_usage
        exit 1
        ;;
esac
