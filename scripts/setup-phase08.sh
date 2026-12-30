#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Setup Phase 08: n8n workflows and MCP configuration
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/setup-phase08.sh [-h|--help]

Writes /data/n8n-credentials/README.md and /data/n8n-workflows/README.md with
sudo, replacing them, and gives both directories to the user running it, also
under sudo.

Environment:
  WORKSTATION_HOST  address written into the credentials notes (default: docker/.env)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

source "$(dirname "${BASH_SOURCE[0]}")/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/storage-owner.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/storage-owner.sh"  # run_owner

echo "=== Phase 08: Setup Agentic Configuration ==="
echo ""

# Create n8n credentials template (optional — users create via UI)
sudo mkdir -p /data/n8n-credentials
sudo tee /data/n8n-credentials/README.md <<EOF
# n8n Credentials

Store credential templates here. n8n UI at https://ai.local/n8n/ to add credentials:

1. **Kovati LLM (OpenAI Compatible)**, the active loadout's chat model (#290)
   - Type: OpenAI API
   - Base URL: http://loadout-manager:8801/v1   (model: kovati-chat)
   - API Key: LLM_PROXY_API_KEY from docker/.env, or any non-empty string if unset

1b. **Embeddings (OpenAI Compatible)**
   - Type: OpenAI API
   - Base URL: http://loadout-manager:8801/v1   (model: nomic-embed-text)
   - API Key: as above

2. **Loadout Manager**
   - Type: HTTP Header Auth
   - Base URL: http://${WORKSTATION_HOST}:8800
   - Header: Authorization: Bearer <API key>, made in the web UI under Expose → API Keys
     with the scope Full access (a Read-only key can't activate a loadout).
     Needed only while the API requires sign-in; GET /status works without one

3. **Localhost SSH** (for remote command execution)
   - Host: ${WORKSTATION_HOST}
   - Port: 22
   - User: kasemo
   - Auth: key-pair or password

4. **PostgreSQL** (tables for your own workflows; n8n itself uses SQLite)
   - Host: postgres
   - Port: 5432
   - User: n8n
   - Password: N8N_DB_PASSWORD from docker/.env
   - Database: n8n

   Dify's database can't be used here: it is on a network of its own, which n8n is not on.
EOF

sudo mkdir -p /data/n8n-workflows
sudo tee /data/n8n-workflows/README.md <<'EOF'
# n8n Workflow Templates

Reference workflows for common AI workstation tasks.

**Files:** of the shared folders, n8n sees only /data/n8n-files, as /files. A node can't
open other paths under /data; reach those with an SSH node (Localhost SSH credential).
Create the folders used below once, on the workstation:

    sudo install -d -o 1000 -g 1000 /data/n8n-files/{inbox,processed,images}

## 1. Health Monitor
Check Loadout Manager every 5 minutes:
- Trigger: Cron (every 5 min)
- Node: HTTP Request → Loadout Manager /status
- Node: IF → GPU temp > 85°C? → Send alert
- Node: Slack/Email notification

## 2. Training Pipeline
Trigger training job and monitor:
- Trigger: Webhook (POST /training)
- Node: HTTP Request → Loadout Manager POST /stop. A training loadout is refused while
  another one is active. This ends whatever runs, also a training run in progress
- Node: HTTP Request → GET /status, repeat until "switching" is false; go on only if
  "active_profile" and "last_error" are both null
- Node: HTTP Request → POST /activate/training-lora-text: the axolotl container starts
  training by itself
- Node: HTTP Request → GET /status, repeat until "switching" is false; go on only if
  "active_profile" is training-lora-text and "last_error" is null
- Node: SSH → docker ps -aq --filter name=^axolotl$ --filter status=exited, repeat
  until it prints an ID. Give up when /status no longer shows training-lora-text as
  active: a stop or a switch removes the container
- Node: SSH → docker wait axolotl: prints the exit code, 0 = training succeeded.
  Checkpoints are in /data/checkpoints/axolotl
- On an HTTP error or a check that fails: notify and end the workflow
- Node: Notify via webhook

## 3. Content Generation
Text → prompt enhancement → image generation. Works only while the loadout
image-studio is active: it runs ComfyUI and a chat model.
- Trigger: Webhook (POST /generate)
- Node: LLM (Kovati LLM credential, model kovati-chat) → Enhance prompt
- Node: HTTP Request → ComfyUI POST http://comfyui:8188/prompt → "prompt_id"
- Node: HTTP Request → poll /history/<prompt_id> until it lists outputs, then GET /view
  (upscale in the same ComfyUI workflow: "Upscale Image (using Model)")
- Node: Save under /files + return

## 4. RAG Document Ingestion
Watch folder → chunk → embed → store. Embeddings work only while the active loadout
runs vllm-embed, as the default inference-4gpu does.
- Trigger: Local File Trigger (watch /files/inbox)
- Node: Read/Write Files from Disk → Extract From File → text
- Node: Chunk node (1000 token chunks)
- Node: Embeddings (Embeddings credential, model nomic-embed-text)
- Node: Qdrant Vector Store (http://qdrant:6333) → insert
- Node: Execute Command → mv the file to /files/processed

## 5. Dataset Curation
Filter quality → tag → copy to the training images:
- Trigger: Local File Trigger (watch /files/images)
- Node: Read/Write Files from Disk → load image
- Node: Quality check → score. kovati-chat can't do this: it takes no images. Use a
  vision model of your own, or a rule such as a minimum size
- Node: IF score > 0.7 → continue
- Node: SSH → copy /data/n8n-files/images/<file> to /data/datasets/images/raw/
- Tag the images in Label Studio. A loadout switch stops it; training-lora-image
  starts it again, after a POST /stop
EOF

# The invoking user owns them, also under `sudo bash ...`. As plain root there is
# no such user: ownership is left as it is.
OWNER=$(run_owner)
if [ "${OWNER%:*}" != 0 ]; then
    sudo chown -R "$OWNER" /data/n8n-credentials /data/n8n-workflows
fi

echo "✓ Created /data/n8n-credentials/"
echo "✓ Created /data/n8n-workflows/ with reference templates"
echo ""
echo "Next: Visit n8n UI at https://ai.local/n8n/ (port 5678 is loopback only) to:"
echo "  1. Create owner account"
echo "  2. Add credentials (vLLM, Loadout Manager, SSH, etc.)"
echo "  3. Build first workflow from templates above"
