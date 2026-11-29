# Alert notifications (Alertmanager external channel)

By default alerts go nowhere outside the box. Every Alertmanager receiver posts
to the Loadout Manager webhook (`/api/alerts/webhook`), which records firing and
resolved alerts in the alert history and activity feed on the Monitor page. The
receiver is still named `log-only`. Nobody is paged.

This runbook enables an optional second destination: any HTTP endpoint that
accepts a webhook POST, e.g. [ntfy](https://ntfy.sh) for phone push. The repo
does not pick a channel or a server; that is your decision (see "Decisions").

## Enable

1. Choose the endpoint. For ntfy that is `https://<server>/<topic>`. The topic
   name is the only access control on a public ntfy server, so use a long random
   one (`openssl rand -hex 16`) and treat the whole URL as a secret.
2. Put it in `docker/.env`:

   ```
   ALERTMANAGER_EXTERNAL_WEBHOOK_URL=https://ntfy.example.org/kovati-3f9c...
   ```

3. Recreate Alertmanager (a plain `restart` also works; `/-/reload` does not,
   see "How it works"):

   ```bash
   docker compose -f docker/compose.monitoring.yml up -d --force-recreate alertmanager
   docker logs alertmanager 2>&1 | grep alertmanager-start
   # alertmanager-start: external webhook receiver enabled
   ```

4. Send a test alert (warning goes out, `info` does not):

   ```bash
   docker exec alertmanager amtool alert add TestExternal severity=warning component=test \
     --annotation=summary=test --alertmanager.url=http://127.0.0.1:9093
   ```

   It is delivered after `group_wait` (30 s). Subscribe to the topic in the ntfy
   app first.

## Disable

Empty the variable (or remove the line) and recreate Alertmanager. The log says
`ALERTMANAGER_EXTERNAL_WEBHOOK_URL unset, log-only`.

## What gets sent

- Severity `warning` and `critical`. `info` (GPUPressure) stays in-app only.
- It is **in addition to** the in-app receivers (`continue: true`), never
  instead of them, so the Monitor page history is complete either way.
- Resolved notifications are sent too (`send_resolved: true`).
- The body is Alertmanager's raw webhook JSON. ntfy shows that JSON as the
  message text; it works, but it is not pretty. ntfy can template webhook
  payloads into a title and body (see ntfy's "message templating" docs); append
  its parameters to the URL in `.env`. That formatting is not set up or tested
  here.
- Repeats follow the existing route settings (`repeat_interval` 1 h for critical
  GPU alerts, 2 h for other critical, 4 h default).

## How it works

Alertmanager cannot read environment variables in its config or include a
receiver conditionally. `configs/prometheus/alertmanager-start.sh` (the
container entrypoint) therefore:

- with a valid `http://` or `https://` URL: writes it to a `0600` file and uses
  `alertmanager.yml` as-is. The `external` receiver reads the URL from that file
  (`url_file`), so the secret is never in a committed file or in the process
  arguments;
- otherwise (unset, empty, or not an http(s) URL; the last also logs a warning):
  deletes the lines between `# >>> external-receiver` and `# <<< external-receiver`
  in `alertmanager.yml`, leaving the log-only configuration.

The rendered copy is `/tmp/alertmanager.yml` inside the container. Edit
`configs/prometheus/alertmanager.yml` and recreate the container; reloading only
re-reads the rendered copy.

## Decisions for the operator

- Which channel and server (self-hosted ntfy, ntfy.sh, a Slack-compatible
  bridge). Anything that accepts a JSON POST works through this variable. Slack,
  email and others need their own receiver block (an example is at the bottom of
  `alertmanager.yml`).
- Which severities leave the box. The route in `alertmanager.yml` is
  `severity =~ "warning|critical"`; narrow it to `critical` for fewer pushes.
- ntfy authentication if the server needs a login: Alertmanager's webhook
  `http_config` can carry credentials, but this setup does not wire it; a
  `https://user:password@host/topic` URL is the untested shortcut.
