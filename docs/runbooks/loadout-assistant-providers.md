# Loadout assistant: providers and saved configs

The Loadout page's assistant can use three kinds of model backend, kept as
named configs of which one is active. In the UI: **Loadout** page, **Loadout
assistant** panel, **Configs** button. With two or more configs, a picker next
to the button sets the active one. The tool loop, the Confirm step for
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

A file written by a newer loadout-manager (a store `version` above the one this
version knows) is neither read nor written over: every assistant request answers
409 until loadout-manager is updated to that version again, or the file is moved
aside to start over with the default config. A saved setting with a value of the
wrong type (a hand edit, for example `"base_url": 7` or `"timeout_s": NaN`) is
listed by name in the config's `problems` and in the settings form, shown as its
default, and kept in the file until a save sets that setting; until then the
config is not used for chat or Test. While the base URL, region or
authentication is invalid, a save or Test does not keep the stored key unless the
request brings one: enter the key again when you repair it. The same holds
when the file lacks one of these settings (removed or misspelled by hand).

`LOADOUT_ASSISTANT_BASE_URL` and `LOADOUT_ASSISTANT_MODEL` change the defaults
of the OpenAI-compatible provider, and `LOADOUT_ASSISTANT_CONFIG_PATH` the file
([configuration.md](../configuration.md#loadout-assistant)). A line in
`docker/.env` does not set them.

* To add one, pick **+ New config…** under **Saved config**, then **Create**.
  Creating does not activate it: choose it in the picker afterwards. **Save**,
  **Test** and **Delete** are in the same panel. The active config cannot be
  deleted.
* A base URL is requested from inside the loadout-manager container, so
  `localhost` there is the container itself. Use a container name (for example
  `http://vllm-4gpu:8000/v1`), a LAN address, or `host.docker.internal` for a
  server on the workstation that listens beyond loopback.
* API keys are write-only: nothing the API returns contains one, and an empty
  key field means "keep the stored key". A stored key belongs to the endpoint it
  was saved for: changing the provider, base URL, Bedrock region or Bedrock
  authentication removes it, so a key is never sent somewhere you did not enter
  it for.
* A key goes into an HTTP header, so **Save**, **Create** and **Test** refuse
  (422) one with a character outside plain ASCII, such as an accented letter or a
  curly quote. A stored key that cannot be sent is left out: the API says
  `api_key_set: false` and `api_key_unusable: true`, and the config's form offers
  **Remove stored key**. Entering a new key and saving replaces it. It stays in
  the file until then, also when the provider or the URL is changed.
* `timeout_s` (5 to 600 seconds, 120 by default; only through the API or the file)
  is the limit for one whole answer of the model. A message can take several of them,
  up to 8, and has three times `timeout_s` for all together, at least 60 seconds and
  at most 15 minutes. After that the chat says so, and names the loadouts it had
  already changed. A slow model that needs more: raise `timeout_s`.
* Test saves nothing. It tries what **Create** or **Save** would store: a new
  config uses only the key typed in the form, never another config's, and a saved
  one with the key field empty uses its own stored key, unless its endpoint was
  changed or **Clear the stored key** is ticked. For OpenAI-compatible and
  Anthropic it lists the models. For Bedrock it sends one short message to the
  configured model (there is no cheap probe on the runtime endpoint), which uses a
  few tokens.
* API: `GET /api/assistant/config` (active, plus `configs`),
  `POST /api/assistant/configs`, `PUT|DELETE /api/assistant/configs/{name}`,
  `POST /api/assistant/configs/{name}/activate` and `/test`, and
  `POST /api/assistant/configs/test` (try a config before creating it; the body
  of `POST /api/assistant/configs`, `name` and `activate` ignored). Writes are
  admin when `LOADOUT_REQUIRE_AUTH=true`. `PUT /api/assistant/config` and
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

* **Region**: an AWS region name; the endpoint follows from it (`cn-` regions
  use `amazonaws.com.cn`).
* **Model**: a model ID, inference profile ID or ARN you have access to. There is
  no default, and Bedrock needs one before chat or Test works. Newer models are
  usually only reachable through an inference profile ID (for example one
  starting with `us.` or `eu.`).
* **Authentication**: choose one of the two below. The form starts on AWS
  credentials.
* **Bedrock API key**: paste the key; it is sent as a bearer token. This needs no
  change to the container.
* **AWS credentials**: nothing to enter in the form, but
  `docker/compose.loadout.yml` gives the container none: it passes no `AWS_*`
  variable and mounts no `~/.aws`. Setting them in `docker/.env` or in your shell
  is not enough. Add one of these to the `loadout-manager` service:
  * under `environment:`, `AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID:-}`,
    `AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY:-}` and, for temporary
    credentials, `AWS_SESSION_TOKEN=${AWS_SESSION_TOKEN:-}`, with the values in
    `docker/.env`;
  * under `volumes:`, the host's `.aws` directory on `/root/.aws:ro`.

  Then recreate the container with `bash scripts/deploy-ui.sh --docker-only`. The
  deploy scripts use only this compose file, so put the change in the file in the
  repository, not in an override file. That is a local change in the checkout:
  `git pull` refuses to overwrite it when the file changes upstream, and
  `docs/runbooks/adapress-next-deploy.md` stops on modified tracked files.
  An instance role is another source in the standard chain. The chain can ask the
  EC2 instance-metadata service; on a host that has none,
  `AWS_EC2_METADATA_DISABLED=true` turns that off (also under `environment:`).
  Requests are signed with SigV4 by `boto3`, which is imported only when this mode
  is used. The credentials need `bedrock:InvokeModel` on the model.

No CI test calls AWS in either mode: the unit tests use mocked HTTP.

## What a hosted provider sees

The assistant sends the conversation and the results of its tools: loadout
names, descriptions, services, VRAM figures, GPU status, and the first line of
the last switch error. No secrets, no container logs. The UI says so whenever a
hosted config is active or being edited. Do not put sensitive text in a loadout
description.

## Switching

A hosted provider (Bedrock, or Anthropic at a host that is not local or on
the LAN) is never counted as running on a managed service, so activate/stop
proposals stay available (you still press Confirm). Confirming
re-checks this against the config active at that moment: a proposal made while a
hosted config was active is refused if you have since activated the local vLLM
config that every switch would stop.
