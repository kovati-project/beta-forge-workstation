# Stable LLM endpoint (n8n, Dify, OpenHands, LAN clients)

Owner decision (2026-12-25, #290): n8n, Dify and OpenHands reach the LLMs through
one stable, OpenAI-compatible address that always forwards to the model of the
active loadout. A loadout switch then needs no change in those tools.

| | |
|---|---|
| Base URL | `http://loadout-manager:8801/v1` |
| Model | `kovati-chat` (the active loadout's chat model) |
| API key | none by default; `LLM_PROXY_API_KEY` from `docker/.env` when set |
| Reachable from | containers on the `ai-workstation` (and `ai-loadout`) Docker network; the LAN only through Caddy at `https://ai.local/v1` with `LLM_PROXY_LAN_API_KEY` ([LAN clients](#lan-clients-continue-copilot-qwen-mcp-bridge-213)) |

Before this, the three tools named one vLLM container (`http://vllm-4gpu:8000/v1`,
model `qwen3.8-27b`), which exists only in the `inference-4gpu` loadouts.

## How it works

loadout-manager runs a second, small listener on port 8801 (`loadout-manager/api/llm_proxy.py`).
It reads the active loadout from its own state and forwards each `/v1/*` request to
that loadout's running vLLM server:

- `model: kovati-chat` goes to the loadout's **primary chat server**: the first vLLM
  service in the profile's `services` list other than `vllm-embed`. The model name is
  rewritten to the server's real served name. For the two-model loadout
  `inference-huihui-fp8-dual` that is `vllm-huihui-coder-fp8`.
- Any model the active loadout serves can also be named directly (the real name,
  vLLM's own aliases such as `current-model`, or `nomic-embed-text` for embeddings) and
  goes to the server that serves it, unchanged.
- `GET /v1/models` lists `kovati-chat` first (its `root` is the real model name,
  `max_model_len` is the real one) and then every model the loadout's servers list.
  Once the chat server has answered, the others get half a second: the models of a
  slower one are missing from that answer. They are in the next one if the list is
  asked for again within about 10 seconds of that server answering, so a client that
  asks less often does not see them in the list. Naming such a model, in a request
  or as `GET /v1/models/<id>`, waits for its server.
- Streaming (`"stream": true`, SSE) is passed through chunk by chunk.

The proxy only forwards. It never starts a loadout or a GPU service; with nothing
running it answers 503. Errors are OpenAI-shaped
(`{"error": {"message", "type", "param", "code"}}`):

| Status | `code` | When |
|---|---|---|
| 503 | `loadout_switching` | a switch or stop is running, also for a request it cut off before the answer began (`Retry-After: 30`) |
| 503 | `loadout_unknown` | right after a restart of loadout-manager, while it does not know yet what runs (`Retry-After: 30`): a switch the restart cut off, until the 30 s check finds its containers or gives up on them (that waits while Docker does not answer); or a state file that could not be read, while it is read again: at most 2 minutes after the start, and not after the manager has saved its state (a Stop, for example). Then it is the loadout served, or `no_active_model` |
| 503 | `no_active_model` | no loadout active, or the loadout has no running vLLM chat server (training, image studio). No `Retry-After`, and `x-should-retry: false`: only activating a loadout ends it, so SDK clients show it at once |
| 503 | `model_not_ready` | the server does not answer yet (connection refused or connect timeout); vLLM takes minutes to load a model after a switch (`Retry-After: 30`) |
| 503 | `access_settings_unavailable` | `docker/.env` cannot be read and never was since start. No `Retry-After`, and `x-should-retry: false` |
| 404 | `model_not_found` | a model name the active loadout does not serve; the message lists what it does serve |
| 404 | `not_found` | not a plain /v1 path: every segment must be letters, digits, `-` or `_`, with single dots only between them; no percent-encoding. `GET /v1/models/<id>` takes any id |
| 413 | `request_too_large` | body over `LLM_PROXY_MAX_BODY_BYTES` (default 16 MiB) |
| 502 | `upstream_closed` | the vLLM server took the request, then closed or reset the connection before its answer began: it stopped, or the request itself made it fail (out of memory on a long prompt, for example). No `Retry-After`, and `x-should-retry: false`, so SDK clients do not send the same generation again. While a switch or Stop runs, it is `loadout_switching` instead: that is what took the server down. A server that was never reached (connection refused, connect timeout) is `model_not_ready` |
| 504 | `upstream_timeout` | no byte from vLLM for `LLM_PROXY_READ_TIMEOUT` seconds (default 600) |
| 401 | `invalid_api_key` | `LLM_PROXY_API_KEY` is set and the request does not carry it; through Caddy: no valid `LLM_PROXY_LAN_API_KEY` / `LLM_PROXY_API_KEY`, or neither is set |

A request in flight when a switch starts is cut off when its vLLM server stops. A stream
that breaks after the answer has started (vLLM stops or stalls) is aborted, so the client
sees a failed connection, not a complete-looking 200.

## Exposure and auth

Port 8801 is in `expose:`, not `ports:`, in `docker/compose.loadout.yml`: it is never
published on the host, so the LAN cannot reach it directly (`tests/test_compose_exposure.py`
and `tests/test_compose_llm_endpoint_290.py` check this); the LAN path is Caddy (next
section). The main API on 8800, which is published, has no `/v1` route.

No key is required by default. Only containers on the Docker networks reach the
port, and they can reach the vLLM containers directly, which have no key either
(FR-08). To require one anyway, set `LLM_PROXY_API_KEY` in `docker/.env` (or on the
Settings page) and put the same key in each tool (below). The proxy reads the key from
`docker/.env` on each request, so loadout-manager needs no recreate (#429). The proxy never sends
the client's `Authorization` header on to vLLM.

## LAN clients (Continue, Copilot, qwen MCP bridge) (#213)

Owner decision 2026-12-25: the vLLM host ports (`:8000-8005`, `:8014`, `:8015`) and
Whisper's `:9099` are bound to `127.0.0.1`, because vLLM runs without `--api-key`. Desktop
clients reach the models through Caddy instead:

| | |
|---|---|
| Base URL | `https://ai.local/v1` (Caddy, port 443) |
| API key | `LLM_PROXY_LAN_API_KEY` from the workstation's `docker/.env`, sent as `Authorization: Bearer <key>` (the normal OpenAI "API key" field) |
| Models | `kovati-chat`, or any model the active loadout serves by its name (`GET /v1/models`), embeddings included |

Caddy (`configs/caddy/Caddyfile.security`, `handle /v1/*` on `ai.local`) sends a request
that carries a Bearer key straight to this endpoint; the endpoint checks the key. Without
`LLM_PROXY_LAN_API_KEY` (or `LLM_PROXY_API_KEY`) set, it refuses every LAN request that
has no Authentik login, so the route is never open without a key. A request without a
Bearer key goes through Authentik forward auth (a browser). The LAN key is accepted only
from Caddy, so setting it changes nothing for n8n, Dify and OpenHands.

The endpoint decides "from the LAN" without relying on `LOADOUT_TRUSTED_PROXIES` alone:
a request that carries Caddy's `X-Kovati-Via` header or any `X-Forwarded-For`, or comes
from a trusted proxy address, needs a key (or, from a trusted proxy only, an Authentik
identity). A wrong `LOADOUT_TRUSTED_PROXIES` or a changed `CADDY_LOADOUT_IP` therefore
locks browser users out but never opens the models. A container that reaches
`loadout-manager:8801` through a proxy adding `X-Forwarded-For` is treated the same way
and needs a key (Dify's SSRF proxy deletes that header, `forwarded_for delete`).

Client requirements: `ai.local` resolves to the workstation (hosts entry, as for the
other Caddy sites) and the client trusts Caddy's internal root CA
(`docs/runbooks/caddy-subpaths.md`; Node-based clients such as Continue may also need
`NODE_EXTRA_CA_CERTS=<root.crt>`).

Old direct URL → new setting (the model name stays what the loadout serves):

| Was | Now |
|---|---|
| `http://<workstation>:8005/v1` (FP8 coder, `huihui-qwen3.8-27b-coder390-abliterated`) | `https://ai.local/v1`, same model name, key `LLM_PROXY_LAN_API_KEY` |
| `http://<workstation>:8004/v1` (FP8 general, `huihui-qwen3.8-27b-abliterated`) | `https://ai.local/v1`, same model name, same key |
| `http://<workstation>:8003/v1` (embeddings, `nomic-embed-text`) | `https://ai.local/v1`, same model name, same key |
| `http://<workstation>:8002/v1` (`qwen3.8-27b`), `:8000`, `:8001`, `:8014`, `:8015` | `https://ai.local/v1`, same model name, same key |
| `ws://<workstation>:9099/...` (`scripts/whisper-realtime.py`) | SSH tunnel `ssh -N -L 9099:127.0.0.1:9099 <user>@<workstation>`, then the script's default `ws://127.0.0.1:9099/...` |

All models share one base URL; the `model` field picks the server. Only the active
loadout's models answer (as before, when the other ports were down); any other name gets
`404 model_not_found` listing what is served. `configs/continue/config.yaml`,
`configs/continue/config.json`, `configs/vscode/chatLanguageModels.json` and
`scripts/test-coding-agent.ps1` use the new URL. Copilot Chat asks for the API key when
the custom endpoint is added (Manage Models).

On the workstation itself the loopback ports still work (`curl localhost:8002/v1/models`).

## Configure the tools

**VS Code Copilot Chat.** `configs/vscode/chatLanguageModels.json` is a template: nothing
reads it from the repository. Add the custom endpoint under Manage Models, then copy the
`Workstation vLLM` entry into your own `chatLanguageModels.json` in VS Code.

**OpenHands.** `docker/compose.codegen.yml` defaults to `LLM_MODEL=openai/kovati-chat` and
`LLM_BASE_URL=http://loadout-manager:8801/v1`, but OpenHands (0.59) uses its own saved
settings and does not fill them in from these. On a new install it has none and starts
no conversation: open it and save the settings once (Settings → LLM, base URL under
Advanced), or save anything and run `bash scripts/deploy-phase11.sh`. From then on
the script syncs model and base URL into them. With a key, set it once in OpenHands'
settings (LLM → API key).
The default `LLM_MAX_INPUT_TOKENS` (229,376) fits the default loadout's 262,144-token
window; a loadout with a smaller window rejects longer prompts.

To use something else, set it in `docker/.env` (do not add an override file:
`update.sh`, `start-all.sh` and the Loadout Manager pass only `compose.codegen.yml`):

| Setting | Default |
|---|---|
| `OPENHANDS_LLM_MODEL` | `openai/kovati-chat` |
| `OPENHANDS_LLM_BASE_URL` | `http://loadout-manager:8801/v1` |
| `OPENHANDS_LLM_MAX_INPUT_TOKENS` | `229376` |
| `OPENHANDS_LLM_MAX_OUTPUT_TOKENS` | `32768` |
| `OPENHANDS_LLM_NATIVE_TOOL_CALLING` | unset (OpenHands decides from the model name) |

For another model of a multi-model loadout, the stable address also takes the served
name, so `OPENHANDS_LLM_MODEL=openai/<served name>` is enough. After a model or base
URL change run `bash scripts/deploy-phase11.sh`; for the other three,
`docker compose -f docker/compose.codegen.yml up -d openhands` is enough, and they
apply to new conversations.

**n8n.** Credentials → New → **OpenAI**: Base URL `http://loadout-manager:8801/v1`, API
key `LLM_PROXY_API_KEY` or any non-empty string. In the OpenAI Chat Model node use
model `kovati-chat` (type it as an expression or ID if the list does not offer it).
The n8n container also has `KOVATI_LLM_BASE_URL` and `KOVATI_LLM_MODEL` set.
Re-point any existing credential that has `http://vllm-4gpu:8000/v1`.

**Dify.** Settings → Model Provider → install **OpenAI-API-compatible**, then add a
model: type LLM, model name `kovati-chat`, API endpoint URL
`http://loadout-manager:8801/v1`, API key as above (any value without a key), context
size and max tokens to suit the smallest loadout you use, streaming on. For
knowledge bases add a Text Embedding model `nomic-embed-text` at the same URL. Edit
an existing provider that names a vLLM container (`vllm-4gpu`, `vllm-huihui-*`) the
same way; apps that use it need no change if the model name stays `kovati-chat`.

## Check it

`bash scripts/validate-phase11.sh` asks `kovati-chat` for one short completion when the
active loadout has a chat model. It asks from inside the `loadout-manager` container
(port 8801 is not published) and sends `LLM_PROXY_API_KEY` when `docker/.env` has one.
Every other chat server of the loadout (`vllm-huihui-fp8` in
`inference-huihui-fp8-dual`) then gets one completion of its own, through the same
address, by a model name its container was started with (`--served-model-name`). The
requests run one after the other, each with a limit of 60 s.

A name goes to the first server of the loadout that serves it. A custom loadout can
therefore hold a server that the stable address never reaches, because each of its
names belongs to an earlier one: the script warns and asks that server directly. Give
it a name of its own in `docker/compose.inference.yml` to reach it through the address.

By hand:

```bash
# from a container on ai-workstation (n8n has wget)
docker exec n8n wget -qO- http://loadout-manager:8801/v1/models
docker exec n8n wget -qO- --header 'Content-Type: application/json' \
  --post-data '{"model":"kovati-chat","messages":[{"role":"user","content":"Say hi"}],"max_tokens":16}' \
  http://loadout-manager:8801/v1/chat/completions
# not on the LAN: from another machine this must fail to connect
curl -m 5 http://<WORKSTATION_HOST>:8801/v1/models
curl -m 5 http://<WORKSTATION_HOST>:8002/v1/models      # loopback only since #213
# the LAN path (from a client that resolves ai.local and trusts Caddy's CA)
curl -s https://ai.local/v1/models -H "Authorization: Bearer $KOVATI_LLM_API_KEY"   # 200
curl -s -o /dev/null -w '%{http_code}\n' https://ai.local/v1/models -H "Authorization: Bearer wrong"   # 401
```

`docker logs loadout-manager | grep 'LLM endpoint'` shows `LLM endpoint on :8801/v1`
at start, or why it did not start (port taken).
