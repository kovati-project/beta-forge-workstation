#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 14 — Operations Runbook: Update System Script
# Manages NVIDIA driver, Docker image, and model updates
# Usage: bash scripts/update-system.sh [driver|images|model-add] [args]

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log_step() { echo -e "${GREEN}[$(date +%H:%M:%S)]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }

COMMAND="${1:-help}"

# Show usage
show_usage() {
    cat <<EOF
${BLUE}Phase 14 — Update System Manager${NC}

${YELLOW}Usage:${NC}
  bash scripts/update-system.sh <command> [args]

${YELLOW}Commands:${NC}
  driver [VERSION]       Update NVIDIA driver (e.g., 595, 580, or latest; 580 minimum)
  images [SERVICE]       Update Docker images (all or specific service)
  model-add <REPO> [NAME]  Download a Hugging Face model for vLLM
  model-remove <NAME> [--force]  Remove a vLLM model directory (refuses if in use)
  check                  Check for available updates
  help                   Show this message

${YELLOW}Examples:${NC}
  bash scripts/update-system.sh driver latest
  bash scripts/update-system.sh images
  bash scripts/update-system.sh images compose.inference.yml
  bash scripts/update-system.sh model-add Qwen/Qwen3.8-27B-FP8 qwen3.8-27b-fp8
  bash scripts/update-system.sh check

EOF
}

# Check for available updates
cmd_check() {
    echo -e "${BLUE}=== Checking for Updates ===${NC}"
    echo ""
    
    # NVIDIA driver
    echo -e "${BLUE}NVIDIA Driver:${NC}"
    if command -v nvidia-smi &>/dev/null; then
        current=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1)
        echo "  Current: $current"
        
        if [ -f /etc/os-release ]; then
            . /etc/os-release
            if [ "$ID" = "ubuntu" ]; then
                available=$(apt list --upgradable 2>/dev/null | grep nvidia-driver | cut -d/ -f1 | head -1)
                if [ -n "$available" ]; then
                    echo "  Available: $available"
                else
                    echo "  Status: ${GREEN}Up to date${NC}"
                fi
            fi
        fi
    else
        echo "  ${RED}nvidia-smi not available${NC}"
    fi
    
    # Docker images
    echo ""
    echo -e "${BLUE}Docker Images:${NC}"
    log_step "Checking for image updates (this may take a minute)..."
    
    # Pull latest manifests without pulling the images
    docker compose -f ./docker/compose.inference.yml pull --dry-run 2>/dev/null | grep -E "^Pulling|Image|already|up to date" || {
        log_warn "Could not check image updates (requires network)"
    }
    
    # Python packages
    echo ""
    echo -e "${BLUE}Python Packages:${NC}"
    if [ -f "requirements.txt" ]; then
        log_step "Checking pip packages..."
        pip list --outdated 2>/dev/null | head -10 || echo "  (pip not available or no updates)"
    fi
}

# Update NVIDIA driver
cmd_driver() {
    local version="${1:-latest}"
    
    echo -e "${BLUE}=== NVIDIA Driver Update ===${NC}"
    
    if [ "$version" = "latest" ]; then
        log_step "Finding latest NVIDIA driver..."
        version=$(apt list --upgradable 2>/dev/null | grep nvidia-driver | grep -oE '[0-9]+$' | head -1)
        if [ -z "$version" ]; then
            log_warn "Already on latest driver"
            return 0
        fi
    fi
    
    # vLLM's pinned image is built on CUDA 13.0, which needs driver >= 580.
    if [[ ! "$version" =~ ^[0-9]+$ ]] || (( version < 580 )); then
        log_error "Driver version must be a branch number >= 580 (got '$version'); vLLM needs CUDA 13.0"
        return 1
    fi

    log_warn "This will stop all GPU services and reboot the system"
    echo -n "Continue? (yes/no): "
    read -r confirm
    if [ "$confirm" != "yes" ]; then
        log_step "Cancelled"
        return 0
    fi
    
    # Backup first
    log_step "Creating backup before driver update..."
    bash ./scripts/backup.sh volumes &>/dev/null || {
        log_error "Backup failed (aborting)"
        return 1
    }
    
    # Stop GPU workloads
    log_step "Stopping GPU workloads..."
    curl -sX POST http://localhost:8800/stop || log_warn "Loadout Manager not reachable"
    sleep 5
    
    # Stop inference services
    log_step "Stopping inference services..."
    docker compose -f ./docker/compose.inference.yml down || true
    docker compose -f ./docker/compose.training.yml down 2>/dev/null || true
    sleep 3
    
    # Update driver
    log_step "Updating NVIDIA driver to version $version..."
    sudo apt update
    sudo apt install -y "nvidia-driver-$version" || {
        log_error "Driver installation failed"
        return 1
    }
    
    log_step "Driver updated. System will reboot in 30 seconds..."
    log_step "After reboot, run: bash scripts/start-all.sh"
    sleep 5
    
    sudo reboot
}

# Update Docker images
cmd_images() {
    local service="${1:-all}"
    
    echo -e "${BLUE}=== Docker Image Update ===${NC}"
    
    # Determine which compose files to update
    local files=()
    if [ "$service" = "all" ]; then
        files=(
            "docker/compose.storage.yml"
            "docker/compose.monitoring.yml"
            "docker/compose.auth.yml"
            "docker/compose.loadout.yml"
            "docker/compose.inference.yml"
            "docker/compose.training.yml"
            "docker/compose.webui.yml"
            "docker/compose.agentic.yml"
            "docker/compose.voice.yml"
        )
    else
        files=("docker/$service")
    fi
    
    # Pull latest images
    log_step "Pulling latest images..."
    for file in "${files[@]}"; do
        if [ -f "$file" ]; then
            log_step "  Updating from $file..."
            docker compose -f "$file" pull || log_warn "Pull failed for $file (continuing)"
        fi
    done
    
    log_step "Images pulled. To apply updates, restart services:"
    echo "  docker compose -f docker/compose.inference.yml up -d --force-recreate"
    
    # Cleanup old images
    log_step "Cleaning up old images..."
    docker image prune -f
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
        log_step "Installing huggingface_hub..."
        pip3 install -q huggingface_hub || { log_error "pip3 install huggingface_hub failed"; return 1; }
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
    done < <(find "$VLLM_MODELS" -maxdepth 1 -type l 2>/dev/null)

    local ids
    if ! command -v docker >/dev/null 2>&1 || ! ids=$(docker ps -q 2>/dev/null); then
        MODEL_USERS_UNSURE+=("cannot query docker, so running containers are unknown")
        return 0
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

# Remove a vLLM model directory. Refuses while a symlink points at it or a running
# container mounts/serves it. When that cannot be determined, refuses unless --force.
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

    echo -e "${BLUE}=== Removing Model: $VLLM_MODELS/$name ===${NC}"
    echo -n "Remove '$name' ($(du -sh "$VLLM_MODELS/$name" 2>/dev/null | cut -f1))? (yes/no): "
    read -r confirm
    if [ "$confirm" != "yes" ]; then
        log_step "Cancelled"
        return 0
    fi

    if rm -rf "${VLLM_MODELS:?}/$name"; then
        log_step "${GREEN}✓${NC} Model '$name' removed"
    else
        log_error "Failed to remove model: $name"
        return 1
    fi
}

# Route to appropriate command
case "$COMMAND" in
    driver)
        cmd_driver "$2"
        ;;
    images)
        cmd_images "$2"
        ;;
    model-add)
        cmd_model_add "$2" "$3"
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
