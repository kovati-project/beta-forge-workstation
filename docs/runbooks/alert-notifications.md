# Alert notifications (webhook, email, API)

By default alerts go nowhere outside the box. Every Alertmanager receiver posts
to the Loadout Manager webhook (`/api/alerts/webhook`), which records firing and
resolved alerts in the alert history (Monitor → Alerts) and in the activity feed
on the Dashboard.
Nobody is paged.

Three ways to get alerts out, all opt-in, none enabled by default. The
webhook is the default receiver: one setting, `ALERT_WEBHOOK_URL`, set to an
ntfy topic URL or a Discord webhook URL, delivers alerts to a phone or a
channel.

| Channel | Direction | What it is |
|---|---|---|
| Webhook (default) | push | an HTTP POST to a URL you choose: ntfy, Discord, a chat bridge or your own endpoint, optionally with a bearer token or basic auth |
| Email | push | SMTP mail to one or more addresses |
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

When loadout-manager cannot save a notification to the alert history (a full
disk, say), it answers 503, and Alertmanager sends the notification again until
it is saved or Alertmanager gives up. The alert is still shown in the history
until a restart, and the enabled channels get it on the first try, not again
for each retry. A retry does not add a second record.

Sometimes an alert ends and Alertmanager never says so, above all when the whole server
restarts while the alert is on. So every minute loadout-manager asks Alertmanager and
Prometheus about the alerts it has as firing (`loadout-manager/api/alert_ends.py`). One that
neither of them has any more, in ten checks in a row, is recorded as resolved with no
duration ("—" in the history), and the channels get a "resolved" message that says "Its end
was not reported". With a `group_interval` of 9 minutes or more, this message can come
before Alertmanager's own.

No alert is ended this way while Prometheus can't know: when it or Alertmanager doesn't
answer, when the alert's rule is gone or can't be evaluated, or when the exporter the alert
comes from doesn't answer (a vLLM server while another loadout runs, say; for an alert that
names no `instance`: any exporter that every loadout needs). An alert whose end wasn't
reported then stays "firing" in the history until this can be checked again, or at most
until its record is 7 days old.
An exporter that answers but no longer has the value, such as a GPU that has dropped out,
looks like an alert that is over. If the disk is full and loadout-manager restarts, the
message can come a second time.

Forwarding lives in loadout-manager, not in `alertmanager.yml`, because
Alertmanager cannot read environment variables, and templating its config at
container start would conflict with `PATCH /api/operations/alert-routing`
(which rewrites that file). `alertmanager.yml` stays static and editable: the
default is `configs/alertmanager/alertmanager.yml`, and Alertmanager runs a copy of
it under `/data/loadout-manager/alertmanager/`
([configs/alertmanager/README.md](../../configs/alertmanager/README.md)).

Sending runs in the background and cannot fail the Alertmanager webhook call. For
transient errors (5xx, 408, 429, connection problems) a message is tried 3 times within
about 12 seconds (longer when the channel doesn't answer at all), then after 1 and 2 more
minutes, and from then on every 5 minutes for up to 24 hours. An attempt that takes longer
than a minute is ended and counts as such an error. When any message gets through, the test
message included, all that wait are sent at once. Permanent errors (401, 403, 404, rejected
SMTP login) are not tried again. The activity feed on the Dashboard says when a channel
starts to fail, when it works again and nothing waits any more, and when a message is lost (`alert_notify` events);
the last result is shown by `GET /api/alerts/channels`.

While a message waits:

- Only the newest state of an alert is kept. If the alert ends before its start could be
  sent, you get only the "resolved" message, never a "firing" after it. With
  `ALERT_NOTIFY_RESOLVED=false` you then get nothing; the alert is in the history.
- It is in `/data/loadout-manager/alert-queue.json`, so a restart doesn't lose it. While the
  disk is full that file can't be written: a restart then can lose a message, or send one
  again that is out of date.
- A message that arrives more than a minute late starts with
  `Sent late: this message is from <time> UTC`. That is when Alertmanager sent it: for a
  reminder, the time of the reminder and not of the alert's start. The JSON format has no
  such line, but each alert's `startsAt`.
- If `GET /api/alerts/channels` shows an `error` for the channel (settings that can't be used, such as
  an unreadable or empty `_FILE`), its messages are kept in the same way. Correct the settings and
  recreate loadout-manager within 24 hours, and they are sent. A token or URL that the
  other side refuses (401, 404) is a permanent error: those messages are lost.
- At most 100 messages wait for each channel. With more, the oldest is dropped, one about
  ended alerts first. Only the loadout-manager log says so.

Secrets, URLs and server messages are never logged or returned: only the
exception class and the HTTP/SMTP status code.

What is sent: warning and critical alerts (`ALERT_NOTIFY_MIN_SEVERITY`, default
`warning`; `info` such as GPUPressure stays in-app) and resolved notifications
(`ALERT_NOTIFY_RESOLVED`, default `true`). The `severity` label is read without
regard to case or surrounding spaces, and `warn` and `crit` mean `warning` and
`critical`. Any other value than `info`, `warning` or `critical` (for example
`page`) counts as `critical`, so it is sent under any
floor. An alert without the label counts as `warning`. Repeats follow the route settings in
`alertmanager.yml` (`repeat_interval` 1 h critical GPU, 2 h other critical, 30 min
other training alerts, 4 h default).

Each firing alert in the ntfy, Discord and email text is followed by a
`runbook:` line: the rule's `runbook_url` annotation, a link to its section of
[alerts.md](alerts.md) (what it means, what to check, the fix). The JSON format
passes every annotation on unchanged, `runbook_url` included.

## Configure

Put settings in `docker/.env` (never committed; `docker/.env.example` lists every
variable), then recreate loadout-manager so it sees them:

```bash
docker compose -f docker/compose.loadout.yml up -d loadout-manager
```

Any secret can instead be a file: set `<NAME>_FILE` to a path as seen inside the
container (`/data/loadout-manager/` is mounted from the host) and the file wins
over `<NAME>`. If a `_FILE` path is set but the file is unreadable or empty, the channel is reported
as not configured and nothing is sent; it never falls back to sending without
the credential.

### Webhook (default)

The quickest setup is one line in `docker/.env`, then recreate loadout-manager
and send the test (see [Check it works](#check-it-works)):

```
# ntfy: pick a long, unguessable topic name; subscribe to it in the ntfy app
ALERT_WEBHOOK_URL=https://ntfy.sh/kovati-<random>
# or Discord: Server settings > Integrations > Webhooks > New webhook > Copy URL
ALERT_WEBHOOK_URL=https://discord.com/api/webhooks/<id>/<token>
```

The URL is a secret: whoever has it can read (ntfy) or post to (Discord) the
channel. It is never logged or returned; `GET /api/alerts/channels` and the UI
show only its scheme and host. `ALERT_WEBHOOK_URL_FILE` can point to a file
holding it instead. Write an `@` in its path or query as `%40`
(`?email=me%40example.com`), and in a user name or password percent-encode `@`,
`/`, `?` and `#` as `%40`, `%2F`, `%3F` and `%23`: some URLs with these bare
cannot be told from one with a password and are refused.

Optional settings:

```
ALERT_WEBHOOK_BEARER_TOKEN=tk_...    # e.g. an ntfy access token for a protected topic
# or
ALERT_WEBHOOK_BASIC_USER=ops
ALERT_WEBHOOK_BASIC_PASSWORD=...
ALERT_WEBHOOK_FORMAT=ntfy            # auto (default) | json | ntfy (= text) | discord
```

The payload format is picked from the URL unless `ALERT_WEBHOOK_FORMAT` is set:

| URL | `auto` sends |
|---|---|
| `https://discord.com/api/webhooks/...` (also `discordapp.com`, `ptb.`/`canary.discord.com`) | `discord` |
| `https://ntfy.sh/...`, or a host whose first label is `ntfy` (`https://ntfy.example.org/...`) | `ntfy` |
| anything else | `json` |

- `json` posts Alertmanager's webhook JSON (version 4) with only the alerts that
  passed the filters. Use it for your own endpoint.
- `ntfy` (also accepted as `text`) posts one plain-text line per alert with
  `Title` and `Priority` headers (5 for critical, 3 for warning), which is what
  ntfy turns into a proper phone notification. Set it explicitly for an ntfy
  server whose host name does not start with `ntfy.`.
- `discord` posts `{"content": ...}`: the alert names in bold, then one line per
  alert, cut to Discord's 2000-character limit. Mentions are disabled, so alert
  text cannot ping `@everyone` or a role.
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
ALERT_EMAIL_FROM=alerts@example.org  # default: the SMTP user if it is an address
```

`ALERT_EMAIL_TO` and `ALERT_SMTP_HOST` must both be set. User and password go
together. Login is refused with `ALERT_SMTP_SECURITY=none`; use starttls or ssl.
Without `ALERT_EMAIL_FROM` and with no `@` in the user name, the sender is
`alerts@<container host name>`, which many mail servers reject.
One mail is sent per notification, with the alert names in the subject.

If the mail server refuses some of the recipients, the others still get the mail, and
the last result is a failure with the number, for example
`1 of 3 recipients not reached (SMTP 550)`. The addresses are not shown. A temporary
refusal (4xx) is tried again like any transient error, only for the recipients that
don't have the mail yet, so a server that wants a wait first (greylisting) gets it. After
a restart in between, the mail goes to all recipients again.

### API (pull)

`GET /api/alerts` returns the currently firing alerts, asked of Alertmanager
(active, not silenced, not inhibited), falling back to the alerts the webhook last
recorded as firing (marked `"source": "history"`) if Alertmanager is unreachable.
It is protected like the other sensitive reads when `LOADOUT_REQUIRE_AUTH=true`:

```bash
curl -s -H "Authorization: Bearer nk_..." http://<host>:8800/api/alerts
```

`GET /api/alerts/history` is the 7-day record. Create keys on the Expose page
(API Keys) or with `POST /api/keys/generate?name=<name>&scope=read-only`. A
`read-only` key is enough for the reads here; without `scope` you get an `admin` key. The Alertmanager webhook takes no API key, because
Alertmanager cannot present one. It has its own secret,
`ALERTMANAGER_WEBHOOK_TOKEN`, and rejects posts without it; only while that is
unset is it open. `scripts/init-secrets.sh` generates it; on an older host add it
with `bash scripts/init-secrets.sh --ensure-webhook-token` and recreate Alertmanager
at once (`docker compose -f docker/compose.monitoring.yml up -d alertmanager`), as
its posts are rejected until then.

## Check it works

In the UI: Monitor page, alert channels section, **Send test**. It shows each
channel's state (host and format, never the URL) and the result. Or over the API:

```bash
# which channels are on, how the last delivery went (no secrets in the answer)
curl -s -H "Authorization: Bearer nk_..." http://<host>:8800/api/alerts/channels
# send a test message to every enabled channel (one attempt, result returned)
curl -s -X POST -H "Authorization: Bearer nk_..." http://<host>:8800/api/alerts/channels/test
```

The test ignores the severity filter. It returns 409 when nothing is configured.
Without enforcement (the default) omit the header; with it, the test needs an
`admin` key. To exercise the chain from Alertmanager onwards (Prometheus is not
involved), add a test alert and wait for `group_wait` (30 s):

```bash
docker exec alertmanager amtool alert add TestExternal severity=warning component=test \
  --annotation=summary=test --alertmanager.url=http://127.0.0.1:9093
```

## Disable

Empty the variables, the `_FILE` ones included (or delete the lines), and
recreate loadout-manager.
`GET /api/alerts/channels` then reports both channels as disabled.

## Notes and limits

- **No message doesn't mean that all is well.** New alerts leave the box only while the
  server, Prometheus, Alertmanager and loadout-manager all run. When one of them is down,
  or the server is off or has no network, no new alert arrives, and no message tells you
  so: the `ServiceDown` alert for loadout-manager itself waits for loadout-manager too.
  Only something outside this server could notice that, and the stack has no such check.
- **"Resolved" can be wrong while Prometheus or an exporter is down.** Alertmanager takes an
  alert that Prometheus stops reporting for some minutes as ended, though nothing was fixed.
  When an exporter doesn't answer, Prometheus itself ends the alerts that come from its
  values. `ServiceDown` (for a vLLM server `ProfileServiceDown`, after 10 minutes) tells you
  about the exporter, but can come after the "resolved"; while Prometheus is down, neither
  comes. Then check on the server itself, for example with `nvidia-smi`.
- After loadout-manager was down, Alertmanager sends it the alerts that began meanwhile and
  are still on, so those arrive late. One that began and ended meanwhile can arrive only as
  "resolved" (when another alert of its group is still on), or not at all; then it is not in
  the alert history either.
- An end can arrive twice. Alertmanager sends alerts in groups (same name and component).
  While another alert of the group is still on, the ended one can be in the group's next
  message again, because Prometheus goes on reporting its end for 15 minutes.
- A start can arrive twice after Alertmanager was cut off (a power loss, say): it saves its
  record of what it sent only every 15 minutes and at a normal stop.
- Delivery is tested here against stubbed SMTP and HTTP, not a real mail server,
  ntfy or Discord. Run the test endpoint once after configuring.
- The repo ships no URL: which ntfy server or Discord channel (or SMTP relay)
  to use is your decision.
- Narrow what leaves the box with `ALERT_NOTIFY_MIN_SEVERITY=critical`.
