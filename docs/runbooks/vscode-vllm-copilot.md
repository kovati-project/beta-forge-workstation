# Connect the vLLM Copilot extension in VS Code

For a client machine that uses the third-party **vLLM-Copilot** extension
(`System-Sciences.vllm-copilot`, checked with 1.50.0 on Linux) against the workstation. Since
the vLLM ports are bound to the workstation's loopback, the only LAN way in is
`https://ai.local`, with a key ([stable LLM endpoint](stable-llm-endpoint.md)).

In the commands, replace `<user>` with your login on the workstation.

## 1. Name and certificate

`ai.local` must resolve to the workstation (an `/etc/hosts` entry). Then copy Caddy's public
root certificate and trust it. Copy only `root.crt`, never the `.key` files.

```bash
ssh -t <user>@ai.local 'sudo cp /data/caddy/certs/caddy/pki/authorities/local/root.crt /tmp/caddy-root.crt && sudo chmod 644 /tmp/caddy-root.crt'
scp <user>@ai.local:/tmp/caddy-root.crt ~/workstation-caddy-root.crt
sudo cp ~/workstation-caddy-root.crt /usr/local/share/ca-certificates/workstation-caddy-root.crt
sudo update-ca-certificates
curl -s -o /dev/null -w '%{http_code} %{ssl_verify_result}\n' https://ai.local/v1/models   # 302 0
```

## 2. Let Node trust it too

The extension and its harness run on Node, which does not read the system store. Add to
`~/.profile`:

```bash
export NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/workstation-caddy-root.crt
```

Then **log out and back in**. "Reload Window" is not enough: the window keeps the old
environment.

## 3. Server and key

1. Set each server's address to `https://ai.local`, without `/v1` (the extension adds it).
2. Open the **vLLM** icon in the Activity Bar, right-click a server under **Dashboard** and
   choose **Update Auth**. This command is not in the Command Palette.
3. Paste `LLM_PROXY_LAN_API_KEY` from the workstation's `docker/.env`. Leave the headers
   step empty.

The extension appears to store the key in your VS Code `settings.json`; take care when
syncing or sharing that file.

All models share this one address, so one server entry is enough; each model is picked by
name (`GET /v1/models`).

## Troubleshooting

| You see | Cause | Do |
|---|---|---|
| `unable to get local issuer certificate` in the *vLLM-Copilot* output log | VS Code has not got `NODE_EXTRA_CA_CERTS` | Step 2, including the log out |
| Connection refused on `:8000`–`:8015` | An old direct address | Step 3 |
| `401` | No key, or the wrong one | Step 3 |
| Server shows a context window of **8.19k** | The dashboard keeps the last model listed, which can be the embeddings model (8,192) | Nothing: each chat model still loads its own limit (see the output log, `Loaded ... ctx`) |
| Server statistics missing, perhaps shown offline | `/health`, `/metrics` and `/version` are not served through this address (404) | Nothing, if chat works |

If the direct ports are needed, an SSH tunnel is the alternative:
`ssh -N -L 8004:127.0.0.1:8004 <user>@ai.local`.
