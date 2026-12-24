#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 14 — Operations Runbook: Systemd Service Setup
# Sets up auto-start and auto-stop of AI Workstation services
# Run once as root to enable auto-start on boot
# Usage: sudo bash scripts/setup-systemd-service.sh

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_step() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }

# Check if running as root
if [ "$EUID" -ne 0 ]; then
    log_error "This script must be run as root (use: sudo bash setup-systemd-service.sh)"
    exit 1
fi

log_step "=== Setting up Systemd Services for AI Workstation ==="
echo ""

# Determine paths
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
USER_NAME="${SUDO_USER:-$(whoami)}"
USER_HOME=$(eval echo ~$USER_NAME)

log_step "Project directory: $PROJECT_DIR"
log_step "User: $USER_NAME ($USER_HOME)"
log_step "Starting scripts location: $PROJECT_DIR/scripts"
echo ""

# Verify required scripts exist
if [ ! -f "$PROJECT_DIR/scripts/start-all.sh" ]; then
    log_error "start-all.sh not found at $PROJECT_DIR/scripts/"
    exit 1
fi

if [ ! -f "$PROJECT_DIR/scripts/healthcheck.sh" ]; then
    log_error "healthcheck.sh not found at $PROJECT_DIR/scripts/"
    exit 1
fi

if [ ! -f "$PROJECT_DIR/scripts/backup.sh" ]; then
    log_error "backup.sh not found at $PROJECT_DIR/scripts/"
    exit 1
fi

log_step "All scripts found"
echo ""

# One ExecStop per stack. Every compose file is its own project (`name:` at the
# top of the file), so they must NOT be merged into a single `down`: that
# collapses to one project (ai-storage) and stops only the storage stack (#134).
# `--profile '*'` also stops the services behind profiles (vLLM, Kohya, ComfyUI).
# The `-` prefix keeps one failing stack from skipping the ones after it.
# Whisper (STT) is a loadout member in compose.inference.yml (profile `whisper`, #250),
# so the inference line stops it; compose.voice.yml now holds only Piper.
# Reverse of the start order; configs/systemd/ai-workstation.service is the same
# list (scripts/tests/test-script-defects.sh checks both).
EXEC_STOP=""
for stack in webui agentic codegen voice training studio inference loadout caddy auth monitoring storage; do
    EXEC_STOP+="ExecStop=-docker compose -f $PROJECT_DIR/docker/compose.$stack.yml --profile '*' down"$'\n'
done
EXEC_STOP="${EXEC_STOP%$'\n'}"

# Create systemd service for startup
log_step "Creating systemd service: ai-workstation.service"

cat > /etc/systemd/system/ai-workstation.service <<EOF
[Unit]
Description=AI Workstation Services
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
User=$USER_NAME
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/scripts/start-all.sh
${EXEC_STOP}
TimeoutStartSec=600
TimeoutStopSec=300
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

chmod 644 /etc/systemd/system/ai-workstation.service
log_step "✓ Service created: /etc/systemd/system/ai-workstation.service"
echo ""

# Daily backup timer: one definition, in scripts/install-backup-timer.sh.
# (The copy that used to live here had Requires= on its service, which ran a
# backup every time the timer started, two OnCalendar lines, and User=$USER_NAME,
# which cannot write the root-owned /data/backups.)
log_step "Installing backup timer (scripts/install-backup-timer.sh)"
bash "$PROJECT_DIR/scripts/install-backup-timer.sh"
echo ""

# Create health check timer (optional, every 6 hours)
log_step "Creating systemd timer: ai-workstation-healthcheck.timer"

cat > /etc/systemd/system/ai-workstation-healthcheck.service <<EOF
[Unit]
Description=AI Workstation Health Check
After=ai-workstation.service
Wants=network-online.target

[Service]
Type=oneshot
User=$USER_NAME
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/scripts/healthcheck.sh
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/ai-workstation-healthcheck.timer <<EOF
[Unit]
Description=Run AI Workstation Health Check Every 6 Hours

[Timer]
OnBootSec=5min
OnUnitActiveSec=6h
Persistent=true
AccuracySec=1min

[Install]
WantedBy=timers.target
EOF

chmod 644 /etc/systemd/system/ai-workstation-healthcheck.service
chmod 644 /etc/systemd/system/ai-workstation-healthcheck.timer
log_step "✓ Health check timer created"
echo ""

# Reload systemd daemon
log_step "Reloading systemd daemon..."
systemctl daemon-reload

echo ""
echo -e "${GREEN}=== Setup Complete ===${NC}"
echo ""
echo "Available commands:"
echo ""
echo "  Start services (manually):"
echo "    systemctl start ai-workstation"
echo ""
echo "  Enable auto-start on boot:"
echo "    systemctl enable ai-workstation"
echo ""
echo "  Disable auto-start on boot:"
echo "    systemctl disable ai-workstation"
echo ""
echo "  View status:"
echo "    systemctl status ai-workstation"
echo "    systemctl status ai-workstation-backup.timer"
echo "    systemctl status ai-workstation-healthcheck.timer"
echo ""
echo "  View logs:"
echo "    journalctl -u ai-workstation -f"
echo "    journalctl -u ai-workstation-backup.service"
echo ""
echo "  View timer schedules:"
echo "    systemctl list-timers --all"
echo ""
echo -e "${YELLOW}Next steps:${NC}"
echo "1. Enable auto-start: sudo systemctl enable ai-workstation"
echo "2. Test startup: sudo systemctl start ai-workstation"
echo "3. Monitor: sudo journalctl -u ai-workstation -f"
echo ""
echo "Backup will run daily at 2 AM"
echo "Health check will run every 6 hours (starting 5 min after boot)"
echo ""
