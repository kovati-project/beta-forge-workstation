# Runbook: Rotate the PostgreSQL role passwords (langfuse, n8n, dify)

**Applies to:** a live workstation whose shared Postgres (`postgres` container,
`docker/compose.storage.yml`) was first initialised from a `configs/postgres/init.sql`
that was committed to this repo.

**Why this exists:** until `init.sql` became a gitignored, template-rendered file, the
three role passwords below were committed in plain text to a public repository and are
still present in git history. Treat them as compromised. Rewriting history does not
un-leak them; only rotating them on the live host does.

**From the UI:** Settings → Secrets → Rotate (`POST /api/secrets/<KEY>/rotate`) now
follows this same procedure for `POSTGRES_ADMIN_PASSWORD`, `LANGFUSE_DB_PASSWORD`,
`N8N_DB_PASSWORD`, `DIFY_DB_PASSWORD` (both instances) and `AUTHENTIK_PG_PASSWORD`:
`ALTER ROLE` first (SQL on stdin, never in argv), then `docker/.env`, then
`up -d --force-recreate` of the consumers that are running or restarting. If an `ALTER ROLE` fails,
roles already changed are put back and `docker/.env` is not touched. If it fails without saying
whether it took effect (it timed out, the connection was lost, or the process was killed), that role
is set back too and the response says the outcome is uncertain: the first statement may still be
running and apply afterwards. Once the database answers, check that services can log in, or rotate
that secret again (the loadout-manager log names the role). A database
container that was never created (e.g. `dify-db` on a host without Dify) is skipped and
reported as `not_deployed`; a stopped one blocks the rotation until it is started. Only
Docker's `No such container` answer counts as never created: if the check fails in any other
way (it timed out, permission denied), that secret is not rotated and nothing is changed for it.
Fix Docker access (the loadout-manager log has the error), then rotate again. "Rotate all" still
rotates the secrets whose checks succeed. If the Docker daemon does not answer at the start, the
whole request is refused (503) and nothing is changed.
A running consumer whose database or Redis does not get healthy within
`DB_WAIT_TIMEOUT` seconds is not recreated: the response lists it as `held back` with
the reason, the command that gets the database or Redis in the way going, and, after
that, what to run for the consumer. Until then it runs with the old value.

The command for a database goes by its container: `start` if it is stopped (the password
is in its data volume, so this brings no old one back), `unpause` if it is paused,
`restart` if it is up but not healthy (look at its logs first, and leave one that is
still starting or recovering), `up -d --no-recreate` if it has no container or its state
cannot be told. None of these recreates an existing database container. A container that
is being removed is to be tried again once that has finished. A Redis gets the same,
without `--no-recreate`; where the password it was created with cannot be compared with
`docker/.env` (a `${...}` there, a failed inspect), `up -d`, which applies a changed one,
comes first.

The commands for the consumers go by what each container is at that moment: no `up` command starts a
stopped service or creates one that has no container, and where that cannot be told (or
the container is paused) both are given to choose from. A Redis that they need is the
exception, as it has to run: the response gives the command that creates, starts or
unpauses it, or the commands for each case where its state cannot be told. A consumer of a Redis that could not
be recreated, or that still has another
password than `docker/.env` (also from an earlier rotation), is held back too: recreate
the Redis first, then the consumer, as the response says. Update stack, rollback,
Operations > Restart and starting a service from Tools refuse it the same way. A stopped consumer (e.g. an
exited `langfuse`) is recreated too and left stopped (`up --no-start`), so that a later
`docker start` or Tools start uses the new value; one whose container was never created
gets none. It is held back only while its Redis has the old password.

Rotate and Rotate All are refused (409, nothing changed) while a loadout switch or stop, another
rotation, an image update, a rollback, a config update, an Operations restart, a start or stop of
a GPU service from Tools, or an automatic whisper restart is running; the message says which.
While an Operations restart still waits for a database, a rotation is accepted; the restart is
then refused.
Try again when it has finished. The other way round, an image update, a rollback, a config
update and an Operations restart are refused while a rotation runs; a start or stop of a GPU
service from Tools is not. Rotation is also refused, with nothing changed, if `docker/.env` has a
line compose cannot read, or if the current database password there refers to a
variable (`$NAME`, `${...}`) or is double-quoted with `\a`, `\b`, `\f`, `\v` or `\0`:
write the value itself first. It does **not** take the backups in step 3 or re-render `init.sql`
(step 6); do both yourself. The steps below remain the manual path and the reference
for what the API does.

**When a secret was last rotated.** A rotation made through the UI or the API that changed
the value is recorded in `/data/loadout-manager/secret_rotations.json` (times only, never a
value or a hash of one), shown in the Last Rotated column and returned by `GET /api/secrets`:

| field | with a record | without one |
|---|---|---|
| `last_rotated` | UTC time, `2026-01-31T12:00:00Z` | `null` |
| `rotation_record` | `"recorded"` | `"not_recorded"` |
| `all_services_recreated` | `false` if a service that uses the secret failed to recreate, was held back, or the rotation was cut off before that; else `true` | `null` |

A failed or rolled back rotation leaves the earlier record as it was, also one that could not
be fully rolled back (the response says so). `all_services_recreated` is what happened at the
time: recreating a service by hand afterwards does not change it, only a later rotation of that
secret does. If the time cannot be written (`Could not record the rotation time` in the
loadout-manager log) the rotation still succeeds and the record can stay the earlier one. If
the time is written but the later write, that every service was recreated, fails, the record
shows the new time with `all_services_recreated` `false` although they all were. The log line
is the same, and the record stays so until another rotation of that secret.

**"Not recorded" does not mean never rotated.** Not tracked: the manual steps below,
`scripts/init-secrets.sh` (a full run over an existing `docker/.env` generates new values),
any other edit of `docker/.env`, including restoring an earlier copy, and rotations made
before the times were recorded. A time shown says nothing about such a change made after it.

**Afterwards, recreate the database whose superuser password changed.**
`POSTGRES_ADMIN_PASSWORD`, `DIFY_DB_PASSWORD` and `AUTHENTIK_PG_PASSWORD` are also the
`POSTGRES_PASSWORD` of `postgres`, `dify-db` and `authentik-postgres`. Rotation never
recreates a database container, so its definition now differs and Update stack and
`update.sh` report "Manual update needed" until you do. The new password works already
(Postgres ignores `POSTGRES_PASSWORD` on an existing data volume). Back up first
(`sudo bash scripts/backup.sh volumes`; stop if it fails), then run **only** the block
for each password that changed. A recreate restarts that database. Each command stops
it first with 60 s to shut down cleanly (a container made before the compose files set
that has only 10 s). On a host without Dify or Authentik the stop fails with
`No such container` and nothing is created.

**If the recreate fails after the stop** (run outside the repository directory, a variable
missing from `docker/.env`, a failed pull), the database stays down.
`docker start <container>` (`postgres`, `dify-db` or `authentik-postgres`) brings the old
container back; fix the error and run the block again later. If compose had already made the
new container, this starts that one: check `docker logs <container>`. If there is no such
container, it was removed, or `docker ps -a` shows it as `<hash>_<container>` (an interrupted
recreate). Its data is kept outside it: fix the error, then run only the
`docker compose` part of the block (after `&&`), in the repository directory.

`POSTGRES_ADMIN_PASSWORD`:

```bash
docker stop -t 60 postgres && docker compose --env-file docker/.env -f docker/compose.storage.yml up -d --no-deps postgres
```

`DIFY_DB_PASSWORD`:

```bash
docker stop -t 60 dify-db && docker compose --env-file docker/.env -f docker/compose.agentic.yml up -d --no-deps dify-db
```

`AUTHENTIK_PG_PASSWORD`:

```bash
docker stop -t 60 authentik-postgres && docker compose --env-file docker/.env -f docker/compose.auth.yml up -d --no-deps postgres
```

All values in this document are placeholders. Never paste a real password into a
ticket, a commit message, a chat, or a shell command line that ends up in history.

---

## 1. What is being rotated, and who uses it

| Role (in shared `postgres`) | `docker/.env` key | Consumer | Restart needed |
| --- | --- | --- | --- |
| `langfuse` | `LANGFUSE_DB_PASSWORD` | `langfuse` container, via `DATABASE_URL` in `docker/compose.storage.yml` | yes, recreate `langfuse` |
| `n8n` | `N8N_DB_PASSWORD` | nobody today (n8n runs on SQLite, `DB_TYPE=sqlite` in `docker/compose.agentic.yml`) | no |
| `dify` | `DIFY_DB_PASSWORD` | no service uses the *shared* `dify` role today; but the same value is the superuser password of the separate `dify-db` container that Dify really connects to | yes, recreate `dify-api`, `dify-worker`, `dify-beat` and `dify-plugin-daemon` |

Notes:

- Rotate all three, including the two that nothing consumes. `postgres` is published on
  `127.0.0.1:5432` and reachable from every container on `ai-workstation`, so an unused
  role with a leaked password is still a login on a reachable database.
- `dify-db` (`postgres:15.20-alpine`, volume `dify-db-data`, `docker/compose.agentic.yml`)
  is a **different** Postgres instance from `postgres`. Compose sets
  `POSTGRES_PASSWORD=${DIFY_DB_PASSWORD}` there, so it very likely holds the exposed
  value too. It needs its own `ALTER USER` (step 5).
- Out of scope here but related: `POSTGRES_ADMIN_PASSWORD` (the `admin` superuser) was
  never in `init.sql`. If you want to rotate it, it follows the same rules (step 4,
  `ALTER USER admin ...`, then update `docker/.env`).

## 2. Why editing `init.sql` does NOT change any password

The official Postgres image runs `/docker-entrypoint-initdb.d/*.sql` **only when the
data directory is empty**, i.e. the very first time the `postgres-data` volume is
initialised. On every later start the entrypoint sees an existing cluster and skips
those scripts entirely.

Consequences:

- Changing `configs/postgres/init.sql`, re-rendering it from the template,
  `docker compose restart postgres`, or `docker compose up -d --force-recreate postgres`
  changes **nothing** about the roles that already exist.
- The only in-place way to change a role password is `ALTER USER ... WITH PASSWORD`
  (this runbook).
- The only other way is destroying the volume (`docker volume rm`), which deletes every
  database in it. Do not do that to rotate a password.

`init.sql` still matters: it is what a *brand new* volume will be initialised with, so
it must be re-rendered after rotation (step 6) or a future rebuild will resurrect the
old passwords.

Related Docker behaviour that bites during rotation: `docker compose restart <svc>`
does **not** re-read `docker/.env`. Use `docker compose up -d --no-deps --force-recreate <svc>`
so the container gets the new environment.

## 3. Prepare

Run on the workstation, from the repo root. Compose files use the external Docker
network `ai-workstation`.

1. Back up the environment file and the databases.

   ```bash
   umask 077
   BK=/data/backups/pre-rotate-$(date +%Y%m%d-%H%M%S)
   sudo install -d -m 700 -o "$USER" -g "$(id -gn)" "$BK" &&
     cp docker/.env "$BK/docker.env" &&
     docker exec postgres pg_dumpall -U admin > "$BK/postgres.sql" &&
     test -s "$BK/postgres.sql" &&
     ls -l "$BK" && echo "backup complete: $BK" || echo "BACKUP FAILED, stop here"
   ```

   Write down the directory it prints: steps 9 and 10 use it as `BK`. It holds
   secrets (the `.env`) and role hashes and all data (the dump). Keep it off any
   synced path. (`sudo` is there because `/data/backups` can belong to root.)

2. Generate three new passwords. They end up in a SQL string literal and in a
   `postgresql://` URL, so keep to `[A-Za-z0-9._~-]` and at least 16 characters
   (`scripts/init-secrets.sh` enforces this when rendering). Hex is simplest:

   ```bash
   openssl rand -hex 16     # run three times, one for each role
   ```

   They are `<NEW_LANGFUSE_DB_PASSWORD>`, `<NEW_N8N_DB_PASSWORD>` and
   `<NEW_DIFY_DB_PASSWORD>` below. Do not reuse any value from the old `docker/.env`,
   git history, or this document.

## 4. Change the roles in the shared `postgres`

Stop the only consumer first so it does not retry with a stale password while the role
changes (a short Langfuse outage is expected):

```bash
docker compose -f docker/compose.storage.yml stop langfuse
```

Preferred: interactive `\password`, which hashes client-side so the cleartext never
appears in shell history, `ps`, or the server log.

```bash
docker exec -it postgres psql -U admin -d postgres
```

```text
\password langfuse
\password n8n
\password dify
\q
```

Scripted alternative (same effect, but the passwords are in clear text: only use it
from a shell with history disabled. A statement that fails is written to the server
log, password included). Replace every `<...>` first, psql accepts a placeholder as a
password:

```sql
ALTER USER langfuse WITH PASSWORD '<NEW_LANGFUSE_DB_PASSWORD>';
ALTER USER n8n      WITH PASSWORD '<NEW_N8N_DB_PASSWORD>';
ALTER USER dify     WITH PASSWORD '<NEW_DIFY_DB_PASSWORD>';
```

Run them with `docker exec -i postgres psql -U admin -d postgres -v ON_ERROR_STOP=1`
feeding the statements on stdin from a heredoc (quoted `'SQL'` delimiter so the shell
does not expand anything).

## 5. Change the role in `dify-db` (the instance Dify really uses)

Skip only if you have confirmed `dify-db` does not hold the exposed value, or Dify was
never deployed (`docker volume ls --filter name=dify-db-data` lists nothing). If the
volume is there but the container is not running, it still holds the old password:
start it first (`docker compose --env-file docker/.env -f docker/compose.agentic.yml
up -d --no-deps --no-recreate dify-db`). Using the `dify` superuser of that instance:

```bash
docker exec -it dify-db psql -U dify -d dify
```

```text
\password dify
\q
```

(or `ALTER USER dify WITH PASSWORD '<NEW_DIFY_DB_PASSWORD>';`). Use the same
`<NEW_DIFY_DB_PASSWORD>` as in step 4 so one `DIFY_DB_PASSWORD` in `docker/.env`
stays correct for both.

## 6. Update `docker/.env`, then re-render `init.sql`

Edit `docker/.env` (mode 600, never commit) and set the three keys to the new values:

```text
LANGFUSE_DB_PASSWORD=<NEW_LANGFUSE_DB_PASSWORD>
N8N_DB_PASSWORD=<NEW_N8N_DB_PASSWORD>
DIFY_DB_PASSWORD=<NEW_DIFY_DB_PASSWORD>
```

`N8N_DB_PASSWORD` may not exist yet in an older `docker/.env`; add the line.

Edit the file in place. loadout-manager mounts that one file, and `sed -i` and many
editors replace it with a new one, which leaves the container on the old content. If
that may have happened, recreate it:

```bash
docker compose -f docker/compose.loadout.yml up -d --no-build --force-recreate loadout-manager
```

Re-render the (gitignored) init script from the tracked template so a future fresh
volume is created with the new values. `--force` is required because the existing
file holds the old passwords:

```bash
bash scripts/init-secrets.sh --render-postgres-init --force
```

This writes `configs/postgres/init.sql` mode 600. It does not touch the running
database (see section 2).

Mode note: the file is rendered mode 600. The postgres image reads it as its own
in-container user, which cannot open a 600 file owned by the host user, so on a
**fresh** volume `scripts/deploy-phase09.sh` opens it to 644 just for the first
initialisation and then restores 600. If you ever rebuild the volume by another route
(plain `docker compose up`), run `chmod 644 configs/postgres/init.sql` first (and
`chmod 600` once the roles exist) or you will see `Permission denied` in
`docker logs postgres` and the roles will not be created. On the existing volume this
does not matter, because init scripts are not read again.

## 7. Restart the consumers (recreate, not restart)

Run only what this host runs: `up -d` also starts a service that is stopped or was
never created. Langfuse (stopped in step 4) picks up `DATABASE_URL` with the new
password:

```bash
docker compose -f docker/compose.storage.yml up -d --no-deps --force-recreate langfuse
```

The Dify services pick up `DB_PASSWORD` (leave out any that is stopped on purpose):

```bash
docker compose -f docker/compose.agentic.yml up -d --no-deps --force-recreate dify-api dify-worker dify-beat dify-plugin-daemon
```

`--no-deps` leaves `dify-db` as it is. Its definition has changed too, so see
"Afterwards, recreate the database" at the top (the data volume and the role password
persist).

Order: roles are already changed (steps 4 and 5) before any container is recreated, so
there is no window where a service starts with a password the database rejects.

## 8. Verify

1. **Old password is rejected.** Do not test with `docker exec postgres psql -h localhost`
   or `-h 127.0.0.1`: the image's `pg_hba.conf` uses `trust` for connections from inside
   the container, so that succeeds with any password and proves nothing. Connect from
   a separate container over the network, which hits the password-checked rule:

   Type the password to test (run this line on its own):

   ```bash
   printf 'password to test: '; IFS= read -rs PGPASSWORD; export PGPASSWORD; echo
   ```

   ```bash
   docker run --rm --network ai-workstation -e PGPASSWORD postgres:16.16-alpine \
     psql -h postgres -U langfuse -d langfuse -c 'select 1'
   ```

   Expected: the **old** value fails with `password authentication failed for user
   "langfuse"`; the **new** value returns one row. Any other error proves nothing.
   Repeat for `n8n` (database `n8n`) and `dify` (database `dify`). `dify-db`, the
   instance Dify uses, is not on `ai-workstation`; test it on its own network:

   ```bash
   NET=$(docker inspect dify-db --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}')
   docker run --rm --network "${NET:?dify-db network not found}" -e PGPASSWORD postgres:16.16-alpine \
     psql -h dify-db -U dify -d dify -c 'select 1'
   ```

   When done:

   ```bash
   unset PGPASSWORD
   ```

2. **Services are healthy on the new credentials.**

   ```bash
   curl -sf "http://localhost:3002/api/public/health?failIfDatabaseUnavailable=true" && echo langfuse ok
   for c in langfuse dify-api dify-worker dify-beat dify-plugin-daemon; do
     echo "== $c"
     logs=$(docker logs --since 10m "$c" 2>&1) || { echo "cannot read logs: $logs"; continue; }
     printf '%s\n' "$logs" | grep -iE 'password|auth(entication)? failed' || echo "no auth errors"
   done
   ```

   If Langfuse is published on a different port on your host (see the validation notes
   on `NEXTAUTH_URL`), adjust the port; the health path is the same.

3. **The repo no longer carries the secret.**

   ```bash
   git ls-files configs/postgres        # expect only init.sql.template
   git check-ignore -v configs/postgres/init.sql
   ```

## 9. Rollback

If Langfuse or Dify will not start after step 7:

1. Do not change the database again until you know which side is wrong. Compare the
   value Langfuse was started with against the role: `docker inspect langfuse` shows
   its environment (treat the output as secret).
2. The quickest consistent state is to set the role back to what `docker/.env` says:
   `\password langfuse` (and likewise for the others) using the value now in
   `docker/.env`, then recreate the service.
3. If `docker/.env` itself is wrong, restore the copy taken in step 3 and repeat from
   step 4. The old values are compromised, so this is a stop-gap, not a resting state.
   In a new shell, set `BK` to the step 3 directory first. `cp` keeps the same file
   (loadout-manager mounts it); the wrong version is kept next to the backup, and
   anything else changed in `docker/.env` since step 3 goes back too.

   ```bash
   cp docker/.env "${BK:?set BK to the step 3 directory}/docker.env.wrong-$(date +%H%M%S)" &&
     cp "$BK/docker.env" docker/.env
   ```

## 10. Afterwards

- Delete the step 3 directory (old `.env` and pre-rotation dump) once verified, or
  move it to your normal encrypted backup location.
- The old values remain in git history of the public repository and in any clone or
  fork made before the history was cleaned. Rotation on the host is what neutralises
  them; assume they are known to third parties.
- Record the rotation date wherever you track credentials. Do not record the values.

## 11. Bring Langfuse up and enable the LLM Traces panel (#31, FR-19)

Use this when `langfuse` is not running, e.g. it exited with `password authentication
failed for user "langfuse"` because the Postgres role and `LANGFUSE_DB_PASSWORD` in
`docker/.env` disagree. Steps 3 to 8 above (rotate, which sets role and `.env` together,
then recreate `langfuse`) are the fix for the mismatch; #75 steps 3 to 5 are the same
thing from the UI. If you only need the roles to match `docker/.env` again (no new
passwords), run `bash scripts/init-secrets.sh --sync-db-role-passwords` instead, then
recreate `langfuse` with the command it prints: see
[the troubleshooting guide](../troubleshooting-runbook.md) (Langfuse P1000).
Once Langfuse is healthy, give loadout-manager API keys:

1. Check Langfuse is up: `docker logs langfuse --tail 20` shows no
   `password authentication failed`, and `curl -s "localhost:3002/api/public/health?failIfDatabaseUnavailable=true"` answers
   `{"status":"OK",...}`.
2. Open the Langfuse UI (`https://langfuse.ai.local`; port 3002 is loopback only).
   On a fresh database, create the first account (sign-up is off by default:
   [Langfuse accounts](caddy-subpaths.md#langfuse-accounts)), then an organization and a
   project.
3. In the project: Settings -> API Keys -> Create new API key. Copy the public key
   (`pk-lf-...`) and the secret key (`sk-lf-...`); the secret is shown only once.
4. Put both in `docker/.env` as `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (see
   `docker/.env.example`). Never paste them into a ticket or chat.
5. No restart is needed: loadout-manager re-reads `docker/.env` on every
   `/api/traces` request, so keys saved in place or on the Settings page apply at once.
   (Recreate it if your editor replaced the file, see section 6, or if you want the keys in
   its start-up environment too.)
6. Verify: `curl -s localhost:8800/api/traces | head -c 300` (with
   `LOADOUT_REQUIRE_AUTH=true` add `-H "Authorization: Bearer nk_..."`). Expect
   `"available":true`. A failure is a 503 whose `detail.message` says why: keys not set,
   keys rejected (401), or Langfuse unreachable at `http://langfuse:3000` (container
   down, or not on the `ai-workstation` network). The UI's LLM Traces panel shows the
   same reason.
