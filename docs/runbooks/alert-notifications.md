# Alert notifications (email, webhook, API)

By default alerts go nowhere outside the box. Every Alertmanager receiver posts
to the Loadout Manager webhook (`/api/alerts/webhook`), which records firing and
resolved alerts in the alert history and activity feed on the Monitor page.
Nobody is paged.

Three ways to get alerts out, all opt-in, none enabled by default:

| Channel | Direction | What it is |
|---|---|---|
| Email | push | SMTP mail to one or more addresses |
| Webhook | push | an HTTP POST to a URL you choose, optionally with a bearer token or basic auth (ntfy, a chat bridge, your own endpoint) |
| API | pull | `GET /api/alerts` returns the currently firing alerts, authenticated with a workstation API key |

"API call" was read as both: the authenticated outbound HTTP call is the
webhook channel with an auth header, and pulling current alerts over the
workstation's own API is `GET /api/alerts`. If you meant something else (for
example a specific vendor API), say so; the webhook channel is the place to add
it.

## How it works

Alertmanager keeps deciding grouping, repeats and resolves exactly as in
its config and sends each notification to
loadout-manager. loadout-manager records it, then forwards it to the enabled
channels (`loadout-manager/api/notify.py`), so there is one notification per
Alertmanager notification, never instead of the in-app history.

Forwarding lives in loadout-manager, not in `alertmanager.yml`, because
Alertmanager cannot read environment variables, and templating its config at
container start would conflict with `PATCH /api/operations/alert-routing`
(which rewrites that file). `alertmanager.yml` stays static and editable: the
default is `configs/alertmanager/alertmanager.yml`, and Alertmanager runs a copy of
it under `/data/loadout-manager/alertmanager/`
([configs/alertmanager/README.md](../../configs/alertmanager/README.md)).

Sending runs in the background and cannot fail the Alertmanager webhook call. A
failed delivery is retried up to 3 times for transient errors (5xx, 429,
connection problems) and not at all for permanent ones (401, 403, 404,
rejected SMTP login). The final failure is logged as an `alert_notify` event in
the Monitor page activity feed, and shown by `GET /api/alerts/channels`.
Secrets, URLs and server messages are never logged or returned: only the
exception class and the HTTP/SMTP status code.

What is sent: warning and critical alerts (`ALERT_NOTIFY_MIN_SEVERITY`, default
`warning`; `info` such as GPUPressure stays in-app) and resolved notifications
(`ALERT_NOTIFY_RESOLVED`, default `true`). Repeats follow the route settings in
`alertmanager.yml` (`repeat_interval` 1 h critical GPU, 2 h other critical, 4 h
default).

## Configure

Put settings in `docker/.env` (never committed; `docker/.env.example` lists every
variable), then recreate loadout-manager so it sees them:

```bash
docker compose -f docker/compose.loadout.yml up -d loadout-manager
```

Any secret can instead be a file: set `<NAME>_FILE` to a path as seen inside the
container (`/data/loadout-manager/` is mounted from the host) and the file wins
over `<NAME>`. If a `_FILE` path is set but unreadable, the channel is reported
as not configured and nothing is sent; it never falls back to sending without
the credential.

### Webhook

```
ALERT_WEBHOOK_URL=https://ntfy.example.org/kovati-3f9c...   # a secret
ALERT_WEBHOOK_BEARER_TOKEN=tk_...                           # optional
# or
ALERT_WEBHOOK_BASIC_USER=ops
ALERT_WEBHOOK_BASIC_PASSWORD=...
ALERT_WEBHOOK_FORMAT=text                                   # optional: json (default) | text
```

- `json` posts Alertmanager's webhook JSON (version 4) with only the alerts that
  passed the filters. Use it for your own endpoint.
- `text` posts one plain-text line per alert with `Title` and `Priority`
  headers (5 for critical, 3 for warning), which is what ntfy turns into a
  proper phone notification.
- Bearer and basic auth are mutually exclusive; setting both disables the
  channel with an error. Credentials over plain `http://` are sent but logged
  as a warning; prefer https.
- Redirects are not followed.

### Email

```
ALERT_EMAIL_TO=me@example.org,oncall@example.org
ALERT_SMTP_HOST=smtp.example.org
ALERT_SMTP_PORT=587                  # default 587 (starttls) or 465 (ssl)
ALERT_SMTP_SECURITY=starttls         # starttls (default) | ssl | none
ALERT_SMTP_USER=alerts@example.org
ALERT_SMTP_PASSWORD=...              # or ALERT_SMTP_PASSWORD_FILE
ALERT_EMAIL_FROM=alerts@example.org  # default: the SMTP user
```

`ALERT_EMAIL_TO` and `ALERT_SMTP_HOST` must both be set. User and password go
together. Login is refused with `ALERT_SMTP_SECURITY=none`; use starttls or ssl.
One mail is sent per notification, with the alert names in the subject.

### API (pull)

`GET /api/alerts` returns the currently firing alerts, asked of Alertmanager
(active, not silenced, not inhibited), falling back to the last alerts the webhook
recorded if Alertmanager is unreachable. It is protected like the other
sensitive reads when `LOADOUT_REQUIRE_AUTH=true`:

```bash
curl -s -H "Authorization: Bearer nk_..." http://<host>:8800/api/alerts
```

`GET /api/alerts/history` is the 7-day record. Create keys in Settings (API keys)
or `POST /api/keys/generate`. The Alertmanager webhook itself stays open because
Alertmanager cannot present a key.

## Check it works

```bash
# which channels are on, how the last delivery went (no secrets in the answer)
curl -s -H "Authorization: Bearer nk_..." http://<host>:8800/api/alerts/channels
# send a test message to every enabled channel (one attempt, result returned)
curl -s -X POST -H "Authorization: Bearer nk_..." http://<host>:8800/api/alerts/channels/test
```

The test ignores the severity filter. It returns 409 when nothing is configured.
Without enforcement (the default) omit the header. To exercise the whole chain
from Prometheus's side, fire a test alert and wait for `group_wait` (30 s):

```bash
docker exec alertmanager amtool alert add TestExternal severity=warning component=test \
  --annotation=summary=test --alertmanager.url=http://127.0.0.1:9093
```

## Disable

Empty the variables (or delete the lines) and recreate loadout-manager.
`GET /api/alerts/channels` then reports both channels as disabled.

## Notes and limits

- Forwarding runs inside loadout-manager. While it is down, Alertmanager's
  webhook calls fail and are retried by Alertmanager, but nothing is sent off the
  box until it is back. This is not an independent paging path.
- Delivery is tested here against stubbed SMTP and HTTP, not a real mail server
  or ntfy. Run the test endpoint once after configuring.
- Which channel and server to use (self-hosted ntfy, ntfy.sh, a chat bridge,
  your SMTP relay) is your decision; the repo ships none.
- Narrow what leaves the box with `ALERT_NOTIFY_MIN_SEVERITY=critical`.
