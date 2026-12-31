# Access model and known security debt

Tracks #33 (TASK-071), the UFW finding FR-08, and #68 (compose bind rewrite).
Operator steps for the firewall itself are in
[../runbooks/ufw-setup.md](../runbooks/ufw-setup.md). This page records what the
access model is today, what it was meant to be, and what closes the gap.

Status when written (2026-11-28): UFW is **disabled** on the host
(`ENABLED=no` in `/etc/ufw/ufw.conf`). The repo-side tooling is ready; enabling
it on the host is step 7 of #75 and has not been done or validated.

## Intended model (Ph01 / Ph13)

```
client (management CIDR) -> ai.local -> Caddy (TLS + Authentik forward-auth) -> service
```

- Services are reachable only through the reverse proxy, which authenticates
  every request.
- Management access should be limited to a management CIDR (a network, or a
  single host such as a jumpbox) plus the Docker bridge subnets, with
  default-deny for other incoming connections. The tool for this is
  `scripts/setup-ufw.sh`: dry run
  `sudo scripts/setup-ufw.sh --allow-from <CIDR> --docker-user`, then add
  `--apply` ([runbook](../runbooks/ufw-setup.md)). Without `--apply` nothing
  changes, and without `--docker-user` Docker-published ports bypass UFW. It has
  not been applied on the live host yet. There is no jumpbox setting in the UI or
  API (`JUMPBOX_IP` was removed, #218).

## Actual model today

```
LAN client -> workstation:<published port> -> service     (no gate)
```

- Ph01 (`ai.local` DNS / reverse-proxy layer) was skipped, and Caddy forward-auth
  (Ph13, #50) does not yet cover everything. Clients therefore connect to each
  service directly on its published host port.
- Some `ports:` entries in `docker/compose.*.yml` still bind `0.0.0.0`. Loopback
  (`127.0.0.1:`) binds: OpenHands `:3003` (#192; Docker socket, no login, reached at
  `https://openhands.ai.local`), and since #213 ComfyUI `:8188`, InvokeAI `:9090`, rembg
  `:8190`, Kohya `:7860`, Unsloth `:8501` / `:8889`, Qdrant `:6333/6334`, Postgres `:5432`,
  Prometheus `:9091`, Alertmanager `:9093`, cAdvisor `:8989`, dcgm-exporter `:9400`,
  Piper `:5000` and SearXNG `:8080`, since #213 (owner decision 2026-12-25) also vLLM
  `:8000-8005`, `:8014-8015` and Whisper `:9099`, since #329 dify-api `:5001` and since #369 dify-web
  `:3010` (Dify is reached at `https://dify.ai.local`; Caddy calls dify-web and dify-api,
  and dify-web the API, by container name), and since #291 the OpenHands overseer API
  `:3004` (reached at `https://overseer.ai.local`; a `/tasks` request with any
  Bearer header skips Authentik and the overseer checks the token, anything else needs an
  Authentik session). Since #68 also Grafana `:3001`, Label Studio
  `:8081`, JupyterLab `:8888` and the MinIO console `:9001`, all under `https://ai.local/`.
  Still on `0.0.0.0`, besides Caddy: Open WebUI `:3000`, loadout-manager `:8800`, MinIO's S3
  API `:9000` (no Caddy route) and Authentik `:9080`/`:9443` (loadout-manager reaches
  `:9080` through the host, and first-time setup opens it in a browser).
  node-exporter `:9100` runs in the host network namespace since #290 (accurate host
  network stats) and listens on `127.0.0.1` and the docker0 gateway
  (`NODE_EXPORTER_DOCKER_GATEWAY`, default `172.17.0.1`) only, where Prometheus reaches
  it as `host.docker.internal`; not on the LAN address. The browser UIs among them are
  reached through Caddy (`comfyui.ai.local`, `invokeai.ai.local`, `kohya.ai.local`,
  `unsloth.ai.local`, Prometheus under `ai.local/prometheus/`); the rest are used by other
  containers (container name, unaffected) or by host scripts on `localhost`. Unsloth's
  JupyterLab `:8889` has no Caddy route: reach it with an SSH tunnel. The MCP servers are
  not published at all (#163, #173), nor is loadout-manager's stable LLM address `:8801`
  (#290, `expose:` only; n8n, Dify and OpenHands reach it by container name).
  LAN clients of the models (Continue, Copilot, the qwen MCP bridge) use it through
  Caddy at `https://ai.local/v1` (#213): a request with `Authorization: Bearer <key>`
  skips forward auth and the proxy checks the key (`LLM_PROXY_LAN_API_KEY`); from Caddy
  it refuses every request while no key is set, unless Authentik forward auth vouched for a
  browser user. Any model the active loadout serves can be named, embeddings included
  ([../runbooks/stable-llm-endpoint.md](../runbooks/stable-llm-endpoint.md)). Whisper has
  no LAN route: `scripts/whisper-realtime.py` uses an SSH tunnel to `127.0.0.1:9099`. A loopback or single-address bind shows up as `ok` in
  `--check`. A `0.0.0.0` port is reachable from anything that can route to the host,
  unless a firewall rule stops it. With UFW off, nothing does.
- Some services still reachable on the LAN have no authentication of their own:
  loadout-manager `:8800` (holds the Docker socket; API enforcement exists but
  is off until `LOADOUT_REQUIRE_AUTH=true`). (Qdrant, Prometheus, Alertmanager, the
  exporters, vLLM and Whisper were such services until #213 bound them to loopback.)
- The four MCP servers do have their own check: a bearer token each
  (`MCP_<SERVER>_TOKEN`, 401 without it), and they are reachable only over the
  `ai-workstation` Docker network by container name
  ([../runbooks/mcp-client-access.md](../runbooks/mcp-client-access.md)). On a
  host upgraded from the single token, the shared `MCP_AUTH_TOKEN` also opens all
  four until `MCP_ACCEPT_LEGACY_TOKEN=0` (#215).
- Caddy fronts a subset (see `configs/caddy/Caddyfile.security`). For those
  services the direct port is a bypass of forward-auth, which is why the
  `--check` report lists them as exposures.

## Known security debt

| Item | Where tracked | Status |
|---|---|---|
| UFW disabled on the host | #33, #75 step 7 | script ready, not applied |
| Docker-published ports bypass UFW | this page, #68 | mitigation in script (`--docker-user`), not applied |
| Internal-only services published on `0.0.0.0` (Postgres, exporters, cAdvisor, Alertmanager and searxng were bound to loopback in #213, dify-api in #329, dify-web in #369, the overseer API in #291) | #68, FR-08, #213, #329, #369, #291 | closed in the repo |
| Direct ports also open for services Caddy fronts | #50, #68 | open for Open WebUI, loadout-manager and Authentik; blocked only by firewall scope |
| vLLM backends have no `--api-key` | FR-08, #213 | mitigated in the repo: host ports on loopback, the LAN goes through `https://ai.local/v1` with `LLM_PROXY_LAN_API_KEY` (#213); containers on the Docker networks still reach vLLM without a key |
| Caddy/Authentik forward-auth incomplete | #50 | open |
| SSH password authentication still enabled | TASK-071 | open |

Until the first two rows are closed, "no service port reachable from outside the
LAN" depends on the network perimeter alone, not on this host.

## n8n and Langfuse (#474)

n8n `:5678` and Langfuse `:3002` have their own logins, so #213 left them on `0.0.0.0`. A login
that nobody has claimed is no protection: n8n without an owner offers the setup form to the
first visitor, and `langfuse:2` lets anyone register unless told not to. Both ports are now
bound to `127.0.0.1`, so the LAN goes through Caddy and Authentik
(`https://ai.local/n8n/`, `https://langfuse.ai.local`), and Langfuse sign-up is disabled by
default ([how to add an account](../runbooks/caddy-subpaths.md#langfuse-accounts)). Anyone
with an Authentik login can still claim an unclaimed n8n, so create its owner account right
after the first start. n8n webhooks are not callable by outside systems
([why](../runbooks/caddy-subpaths.md#n8n-webhooks)).

`healthcheck.sh` and `predeploy-check.sh` check that Authentik, n8n, Open WebUI and Dify have
an owner account
([how to fix](../troubleshooting-runbook.md#an-app-has-no-owner-or-the-api-needs-no-key)).

## OpenHands sandbox ports (#217)

OpenHands starts one `openhands-runtime-<id>` container per conversation through the
Docker socket. Each publishes four host ports from 30000-59999 (command server, VS
Code, two app ports), by default on `0.0.0.0`; the command server runs commands in
the sandbox and this repo sets no key for it. `compose.codegen.yml` binds them to the
Docker bridge gateway instead (`SANDBOX_RUNTIME_BINDING_ADDRESS`, 172.17.0.1) and
points `host.docker.internal` at the same address. `127.0.0.1` is not an option:
`openhands` is on a bridge network and cannot reach the host's loopback, and OpenHands
0.59 takes one URL for all sandboxes, so it cannot address them by container name.

Still reachable, and accepted:

- The host itself and any container on it can connect to `172.17.0.1:<port>`, as
  they could before.
- A machine on the same LAN segment that adds a route to 172.17.0.1 through the
  workstation is not stopped by the bind alone. The `--docker-user` block below
  drops it (no sandbox port is in `PORT_TABLE`); until that is applied it stays open.

Behaviour change: the "Open in VS Code" link and app preview URLs no longer work from
another machine, nor as `localhost` on the workstation. To use one, tunnel it
(`ssh -L <port>:172.17.0.1:<port> <user>@<workstation>`, then open it as
`http://localhost:<port>/...`), or on the workstation replace the host in the URL
with `172.17.0.1`.

Check after a deploy, with a conversation running (all read-only; not yet run on the
host):

```bash
docker ps --format '{{.Names}} {{.Ports}}' | grep runtime     # 172.17.0.1:..., no 0.0.0.0
# includes stopped sandboxes, which keep the bind they were created with:
docker ps -aq --filter name=openhands-runtime- |
  xargs -r docker inspect --format '{{.Name}} {{json .HostConfig.PortBindings}}'
```

`bash scripts/security-hardening-audit.sh` makes the same check, stopped containers
included: it fails on a sandbox or analyzer container bound to every address, and
removes nothing. Remove one it names with `docker rm -f <name>`; that ends a running
session and loses anything installed inside the sandbox (`/workspace` and the
conversation history are kept).

From another machine, `curl -m 5 http://<workstation-ip>:<port>/` must be refused or
time out, and the conversation must reach "ready" and run a command.

The one other container OpenHands 0.59 can start is `openhands-invariant-server`, for
the `invariant` security analyzer. It publishes its port on `0.0.0.0` and `::`, and no
setting changes that, so `compose.codegen.yml` mounts
`configs/openhands/security-options.py` over the analyzer list. The UI still lists
"invariant", but a conversation started with it selected fails and no container is
started. The UI shows only "Failed to create agent session: RuntimeError"; the reason is
in `docker logs openhands`. To fix it, under Settings turn on confirmation mode if it is
off, choose "LLM" or "None" as the security analyzer, and save. The analyzer could not
work here before either: OpenHands looks for it on `localhost`, inside its own
container. A container left from an earlier attempt is not removed by this:
`docker rm -f openhands-invariant-server`.

## Docker bypasses UFW

Docker publishes a port by DNAT in the `nat` table. Packets to a published port
are forwarded to the container, so they traverse the `FORWARD` chain
(`DOCKER-USER`, `DOCKER`), never UFW's `INPUT` rules. Consequently
`ufw default deny incoming` plus per-port `ufw allow from <cidr>` rules protect
host processes such as sshd, but **do not restrict containers' published ports**.

Two mitigations:

1. **DOCKER-USER chain (available now).**
   `scripts/setup-ufw.sh --docker-user` installs a managed block into
   `/etc/ufw/after.rules` that drops new DNAT'd connections to published ports
   unless they come from a management CIDR or a Docker bridge subnet. It matches
   the original destination port (`--ctorigdstport`), i.e. the host port as
   written in the compose file. The allowed ports come from the same
   `PORT_TABLE`, so internal-only ports are dropped from the LAN.
2. **Bind to `127.0.0.1` or the Docker network only (held, #68).** Changing
   `"5432:5432"` to `"127.0.0.1:5432:5432"`, or removing `ports:` for services
   only other containers use, removes the exposure at the source and does not
   depend on firewall state. It requires editing every compose file and
   recreating services, so it is intentionally not part of the UFW work. Done for
   the services listed above (#213); the rest are still `0.0.0.0`.
   `loadout-manager/tests/test_compose_exposure.py` fails on any port in
   `docker/compose.*.yml` published on all interfaces that is not on its allow-list
   (`ALL_INTERFACES`, with the reason for each), so a new one cannot slip in (#369).

Use both eventually: the firewall is the safety net, the bind is the control.

## Tooling

`scripts/setup-ufw.sh` (one script for dry-run, apply and audit):

| Command | Effect |
|---|---|
| `scripts/setup-ufw.sh --allow-from 192.168.1.0/24 --docker-user` | dry run, prints the exact commands |
| `sudo scripts/setup-ufw.sh --allow-from 192.168.1.0/24 --docker-user --apply` | apply (SSH rules first, then ports, defaults deny in / allow out, DOCKER-USER block, enable); idempotent |
| `scripts/setup-ufw.sh --check [--allow-from CIDR]` | read-only audit; exit 0 clean, 1 on findings, 3 when state could not be read (never a pass) |

There is deliberately no default CIDR: a wrong guess locks you out or leaves the
host open. This host is on `192.168.1.0/24` (TASK-070).

`--check` verifies that UFW is active, the default policies are deny incoming /
allow outgoing, the DOCKER-USER block is present in `after.rules` AND loaded
(`iptables -S DOCKER-USER` jumps to `ufw-mgmt-docker`), and (with a CIDR) every
`PORT_TABLE` rule exists. It reads root-only state with `sudo -n` when not
root. If that state cannot be read (no root, no passwordless sudo) the item is
reported `UNKNOWN`, the run ends with `RESULT: UNVERIFIED` and exit code 3:
a cron or CI run as an ordinary user is never reported green. It then reads
every `ports:` entry from `docker/compose.*.yml` and reports each as:

- `ok`: loopback or single-interface bind, or a table port whose allow rule
  was read from live `ufw status`. Without readable state or a CIDR the tag is
  `unverified` instead (the table only says what the script would configure);
  a table port whose live rule is missing is tagged `note` (counted above).
- `UNPARSED`: an entry the audit cannot classify (IPv6 bind, port range,
  long form, variable without default). Counts toward a non-zero exit; review
  it by hand.
- `FINDING`: published but missing from `PORT_TABLE`. Applying would block it
  from the LAN. Add it to the table or stop publishing it. Counts toward a
  non-zero exit.
- `EXPOSED`: known debt. Either an internal-only service (the commented-out
  section of `PORT_TABLE`) published on `0.0.0.0`, or a port that
  `Caddyfile.security` reverse-proxies (`reverse_proxy <service>:<container
  port>`) and that is also open directly. Does not change the exit code.

The vLLM and Whisper ports are not in the table since #213: they are bound to
`127.0.0.1`, and LAN clients reach the models through Caddy (`https://ai.local/v1`,
port 443).

Tests: `bash scripts/tests/test-setup-ufw.sh` (stubs `ufw`, `sudo`, `id`, `ss`).
The tests never touch a real firewall.

## Validation still needed on the host

Not done from the repo side:

1. `sudo scripts/setup-ufw.sh --check --allow-from <CIDR>` before and after.
2. From a LAN client in the CIDR: a representative port (`:8800`) answers.
3. From a client outside the CIDR (e.g. mobile data): published ports time out.
   This is the acceptance criterion of #33.
