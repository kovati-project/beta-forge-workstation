# configs/

Configuration that the compose files and scripts read, plus a few client-side templates.

| Folder | What it is | Used by |
|---|---|---|
| `alertmanager/` | Alertmanager config and entrypoint ([details](alertmanager/README.md)) | monitoring stack |
| `authentik/` | Role groups and application tiles (blueprints and helpers) | auth stack |
| `aws/` | IAM policy for using Bedrock from the OpenHands overseer | codegen stack |
| `axolotl/` | LLM fine-tuning configs | training stack |
| `caddy/` | Reverse proxy, TLS and forward auth | Caddy stack |
| `continue/` | Continue.dev templates for a client machine | you copy them to `~/.continue/` |
| `dcgm/` | Which GPU counters are collected ([runbook](../docs/runbooks/dcgm-counters.md)) | monitoring stack |
| `dify/` | Outbound proxy rules for Dify (SSRF protection) | agentic stack |
| `drivers/` | NVIDIA driver install and verify scripts | host setup |
| `grafana/` | Dashboards and data sources | monitoring stack |
| `hf-model-cards/` | Model cards for the published FP8 checkpoints | `scripts/stage-hf-upload.sh` |
| `kohya/` | SDXL LoRA training settings | training stack |
| `local-4090/` | Models on a client's own GPU ([runbook](../docs/runbooks/local-models.md)) | run by hand on the client |
| `nccl/` | Multi-GPU transport settings for vLLM | inference stack |
| `open-webui/` | Pipe that connects Open WebUI to the MCP servers | you paste it into Open WebUI |
| `openhands/` | Container security options for OpenHands | codegen stack |
| `postgres/` | Template for the database initialisation SQL | storage stack |
| `prometheus/` | Scrape jobs, alert rules and alert routing | monitoring stack |
| `searxng/` | Search engine settings template | web UI stack |
| `sso-ca/` | Where `scripts/setup-sso.sh` writes Caddy's public root certificate | storage and monitoring stacks |
| `systemd/` | Template for the service that starts the stacks at boot | `scripts/setup-systemd-service.sh` |
| `vscode/` | VS Code custom model template for a client machine | copied by hand |
| `workload-1/` | System smoke test ([runbook](workload-1/runbook.md)) | run by hand |
