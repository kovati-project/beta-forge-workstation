# Loadout assistant: providers and saved configs

The Loadout page's assistant can use three kinds of model backend, kept as
named configs of which one is active (Control Panel: Loadout > assistant >
Configs, and the picker next to it). The tool loop, the Confirm step for
switching or stopping, and self-protection are the same for all of them.

| Provider | Talks to | Credentials |
|---|---|---|
| OpenAI-compatible | any `/v1` server: local vLLM, LAN, hosted | optional bearer key |
| Anthropic | Messages API, `<base URL>/v1/messages` | `x-api-key` |
| Amazon Bedrock | Converse API, `https://bedrock-runtime.<region>.amazonaws.com` | Bedrock API key (bearer) or the AWS credential chain (SigV4) |

## Configs

Settings live in `/data/loadout-manager/assistant.json` (mode 0600; it holds
the keys). An older single-config file is read as a config named `default` and
rewritten in the new shape on first use, after the old file is copied to
`assistant.json.v1.bak` (mode 0600, never overwritten; if the copy fails the old
file is left as it was). Rolling back to an older loadout-manager image does not
read the new shape and would fall back to its defaults; to roll back, restore
`assistant.json.v1.bak` over `assistant.json` (it holds only the config as it was
before, so later edits are lost).

* One config is active; the picker in the assistant header switches it. Create,
  edit, Test and Delete are in the Configs panel. The active config cannot be
  deleted.
* API keys are write-only: nothing the API returns contains one, and an empty
  key field means "keep the stored key". A stored key belongs to the endpoint it
  was saved for: changing the provider, base URL, Bedrock region or Bedrock
  authentication removes it, so a key is never sent somewhere you did not enter
  it for.
* Test sends nothing that is saved. For OpenAI-compatible and Anthropic it lists
  the models. For Bedrock it sends one short message to the configured model
  (there is no cheap probe on the runtime endpoint), which uses a few tokens.
* API: `GET /api/assistant/config` (active, plus `configs`),
  `POST /api/assistant/configs`, `PUT|DELETE /api/assistant/configs/{name}`,
  `POST /api/assistant/configs/{name}/activate` and `/test`. Writes are admin
  when `LOADOUT_REQUIRE_AUTH=true`. `PUT /api/assistant/config` and
  `POST /api/assistant/test` act on the active config as before.

## Anthropic

Enter the API key and a model ID. The model is whatever you type (for example
`claude-sonnet-5-5`); there is no built-in default. With the model left empty the
first model the API lists is used. Base URL defaults to `https://api.anthropic.com`;
set it only for a gateway (see `docs/security-api-access.md` for what is
accepted). A base URL on this machine, the LAN or a container name (for example
a vLLM serving `/v1/messages` at `http://vllm-4gpu:8000`, or a LiteLLM proxy) is
not "hosted": it is matched against the managed services like an OpenAI-compatible
backend, so switching stays refused while it is one of them (and `runs_on`
applies), and it is not sent the hosted-provider data notice or error stripping.

## Bedrock

* **Region**: an AWS region name; the endpoint follows from it.
* **Model**: a model ID, inference profile ID or ARN you have access to. There is
  no default, and Bedrock needs one before chat or Test works. Newer models are
  usually only reachable through an inference profile ID (for example one
  starting with `us.` or `eu.`).
* **Bedrock API key**: paste the key; it is sent as a bearer token.
* **AWS credentials**: nothing to enter. The loadout-manager container needs
  credentials from the standard chain: `AWS_ACCESS_KEY_ID` /
  `AWS_SECRET_ACCESS_KEY` (and `AWS_SESSION_TOKEN`) in its environment, a mounted
  `~/.aws`, or an instance/task role. Requests are signed with SigV4 by
  `boto3`, which is imported only when this mode is used. The chain can ask the
  EC2 instance-metadata service; set `AWS_EC2_METADATA_DISABLED=true` on a host
  that has none. The credentials need `bedrock:InvokeModel` on the model.

Neither credentials mode is deployed or tested against AWS by CI: the unit tests
use mocked HTTP.

## What a hosted provider sees

The assistant sends the conversation and the results of its tools: loadout
names, descriptions, services, GPU status, and the first line of the last switch
error. No secrets, no container logs. The UI says so whenever a hosted config is
active or being edited. Do not put sensitive text in a loadout description.

## Switching

A hosted provider (Bedrock, or Anthropic at a host that is not local or on
the LAN) is never counted as running on a managed service, so activate/stop
proposals stay available (you still press Confirm). Confirming
re-checks this against the config active at that moment: a proposal made while a
hosted config was active is refused if you have since activated the local vLLM
config that every switch would stop.
