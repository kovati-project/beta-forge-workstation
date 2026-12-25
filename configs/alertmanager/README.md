# Alertmanager configuration

| File | What it is |
|---|---|
| `configs/alertmanager/alertmanager.yml` | The shipped default. Edit it in git. |
| `/data/loadout-manager/alertmanager/alertmanager.yml` | What Alertmanager runs. Rewritten by `PATCH /api/operations/alert-routing`; editable with `sudo`. |
| `configs/prometheus/alertmanager.yml` | The old location. Nothing reads it except `init.sh`, once. Do not edit or delete it in git: that would stop `git pull` on a host whose copy was changed. |

`init.sh` (run by `alertmanager-init-permissions`) creates the live file, carrying over
a changed `configs/prometheus/alertmanager.yml` on the first run. While the live file is
unedited it follows the default; once edited it is never overwritten.

**Apply a hand edit** of the live file:

```bash
curl -fsS -X POST http://127.0.0.1:9093/-/reload
```

**Go back to the default** (this drops your receivers):

```bash
sudo rm /data/loadout-manager/alertmanager/alertmanager.yml
docker compose -f docker/compose.monitoring.yml run --rm --no-deps alertmanager-init-permissions
curl -fsS -X POST http://127.0.0.1:9093/-/reload
```

Alertmanager resolves relative paths in its config (templates, `*_file` secrets) against
the live directory, so keep files the config refers to there.
