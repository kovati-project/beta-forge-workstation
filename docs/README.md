# Documentation index

Current pages first; [historical](#historical) ones, whose commands you should not run, are at the end.

## Deploying and upgrading

- [Adapress: next deploy](runbooks/adapress-next-deploy.md): update the host from `5ab203c` to current `main` (one-time).
- [Adapress catch-up upgrade](runbooks/adapress-catchup-2026-12.md): steps 0–14 are done on `adapress`, do not re-run them; kept for the details of steps 15–20, which the next deploy cites.
- [Releasing](releasing.md): versions, tags and changelog entries.

## Day-to-day operations

- [Troubleshooting](troubleshooting-runbook.md): diagnose and fix service, GPU and backup problems.
- [Restore onto a new machine](runbooks/restore-new-machine.md): the old machine is lost; rebuild it from a backup run and this repo.
- [What to do when an alert fires](runbooks/alerts.md): one section per alert.
- [Alert notifications](runbooks/alert-notifications.md): send alerts by webhook or email, or read them from the API.
- [What Prometheus collects](runbooks/metrics.md): scrape jobs, and what is not collected.
- [System smoke test](../configs/workload-1/runbook.md): chat, image and training test on all GPUs; takes the models offline.
- [Change the DCGM counters](runbooks/dcgm-counters.md): edit the GPU metrics list without losing all GPU metrics.

## Access and security

- [API authentication, roles and CSRF](security-api-access.md): who can call the Loadout Manager API.
- [Access model and security debt](security/access-model.md): how services are exposed, and what is still open.
- [Authentik login over HTTPS](runbooks/authentik-https.md): serve the login page at `auth.ai.local`.
- [Apps behind Caddy](runbooks/caddy-subpaths.md): the path or hostname of each app, and how to check it.
- [Enable the host firewall](runbooks/ufw-setup.md): UFW, including ports published by Docker.
- [Rotate the PostgreSQL passwords](runbooks/rotate-postgres-passwords.md): the Langfuse, n8n and Dify database roles.

## Models and clients

- [Stable LLM endpoint](runbooks/stable-llm-endpoint.md): one address that follows the active loadout.
- [Loadout assistant providers](runbooks/loadout-assistant-providers.md): OpenAI-compatible, Anthropic and Bedrock configs.
- [MCP server client access](runbooks/mcp-client-access.md): tokens and client setup for the MCP servers.
- [Connect vLLM Copilot in VS Code](runbooks/vscode-vllm-copilot.md): certificate, key and common errors.
- [Local models on a client GPU](runbooks/local-models.md): a fallback when the workstation is away.
- [Convert a model to FP8](runbooks/fp8-block-conversion.md): make a BF16 model load on the A5500s.
- [OpenHands overseer](runbooks/openhands-overseer.md): supervised OpenHands task runs; opt-in, off by default.

## Reference

- [API reference](api-reference.md): every Loadout Manager route and who can call it.
- [What is in `configs/`](../configs/README.md): each folder and what reads it.
- [Environment settings](configuration.md): variables of the Loadout Manager, MCP servers and host scripts that `docker/.env.example` does not list to fill in, and how to set them.
- [Architecture diagram](kovati-architecture.drawio): open with draw.io. Some labels are dated (Ollama, Authentik "planned", OpenHands "planned").
- [Validation reports](validation/): dated `TASK-NNN` check results; records, not instructions.

## Historical

- [Deploy the 2026-11 integration build](runbooks/deploy-integration-2026-11.md): finished; do not follow. Use the Adapress next deploy.
- [Host migration: SearXNG settings and UI build](runbooks/host-pull-migration.md): finished; do not follow. See [the deployment model](../scripts/README.md#deployment-model).
- [Authentik and Caddy debug handoff](authentik-caddy-debug-handoff.md): history of the 2026-06-29 outage, not a runbook.
