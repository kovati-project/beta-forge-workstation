# Known gaps as of 2026-12-25

The source of truth for open work is the
[GitHub project board](https://github.com/orgs/kovati-project/projects/1)
(members only) and the open issues in kovati-project/beta-forge-workstation. This page is a dated
summary of them, grouped by `section:` label, plus the gaps that have no issue
yet. It deliberately has no completeness percentages; if it disagrees with the
board, the board wins.

The 2026-06-06 audits it replaces are archived, and out of date, in
[plan/archive/](archive/).

## Open themes

- **Host checks.** For most open issues the code is on `main` and what is left
  is a check on the workstation. Some need the next deploy first, some a sign-in
  by the owner, and some a loadout switch in an agreed window
  (`needs:profile-switch`).
- **Security hardening.** Password rotation and the firewall (#75, #33),
  non-root containers and network isolation (#68).
- **Training.** The training containers are managed as loadouts, but jobs are
  started by hand inside them, and no run has been validated yet (#22, #23).
- **Backups.** The nightly run still has to succeed on the host (#45), and a
  restore has to be tried there once (#59).

## Open issues by section

An issue with two section labels is listed once.

### section:security
- #75 Deploy main to the host, rotate the leaked passwords, enable UFW: left on the host are the rotation of the three database passwords, steps 16 to 20 of the catch-up runbook (among them the API key, the firewall and the backup timer), and the first accounts of n8n, Dify and Langfuse
- #68 Container hardening: non-root GPU services (draft #372) and an isolated network for the browser and fetch MCP servers (prototype to be built)
- #60 TASK-112: Admin user CRUD against live Authentik: code checked against the pinned version; the owner creates, edits and deletes a test user
- #50 TASK-114: Caddy forward-auth end to end: a signed-in request still to be confirmed
- #217 OpenHands sandbox ports: check the address of a real sandbox while a conversation runs
- #607 Refuse to delete Authentik service accounts: draft #628

### section:operations
- #45 TASK-121: Backup script: a complete run on the host
- #59 TASK-123: Manual backup-to-restore cycle: automated in CI, one run on the host left
- #220 Host validation checklist for 0.2.0: remaining boxes
- #578 Warn when the nightly backup fails or is overdue: merged in #583, waits for a deploy

### section:monitor
- #31 TASK-063: Langfuse: confirm that an account exists; the health check fix waits for a deploy
- #131 GPU headroom and thermals (also loadout, voice): Whisper moved to GPU 2; host measurements left

### section:agentic
- #276 Overseer fixes: done on the overseer branch, not on `main` (draft #567)
- #244 Dify: runs on the host; the owner creates the admin and adds a model provider
- #245 Open WebUI admin and models (also security): one sign-in and a chat answer left
- #58 TASK-103: MCP browser, code-exec and fetch servers: host parts met; one call to each through Open WebUI left, which the owner may waive

### section:resources
- #27 TASK-052: Open WebUI RAG pipeline end to end: wiring checked; an upload and a question in the browser left

### section:expose
- #33 TASK-071: UFW rules: the audit script exists; the rules still have to be applied on the host (step 18 of the catch-up runbook)

### section:voice
- #36 TASK-090: Whisper transcriptions: re-run with Whisper on GPU 2
- #38 TASK-092: Open WebUI voice mode: needs Whisper running (#36) and a browser with a microphone
- #445 Whisper watch follow-ups: two measurements while Whisper runs

### section:settings
- #34 TASK-080: Open WebUI admin settings: stated checks pass; a look at the admin pages left
- #35 TASK-081: Default credentials changed: first-user accounts of n8n, Open WebUI and Langfuse left to confirm

### section:training
- #22 TASK-040: Kohya_ss UI and GPU assignment: the config fix is merged (#611); needs a loadout switch
- #23 TASK-041: Axolotl config and NCCL on 4 GPUs: the config fix is merged (#611); needs a loadout switch

### section:loadout
- #12, #13, #14 TASK-022 to TASK-024: activate `inference-pair-a`, `inference-pair-b` and `inference-4gpu`: need a loadout switch
- #15 TASK-025: VRAM conflict gate: needs a loadout switch
- #17 TASK-027: A switch tears down the previous services: needs a loadout switch
- #18 TASK-028: `dual-stack`: to be removed (owner decision); its live check moves to `inference-huihui-fp8-dual`
- #19 TASK-029: `image-studio`: needs a loadout switch
- #250 Whisper as part of the loadouts (also voice): merged in #261; host check left

### section:dashboard
- #7 TASK-012: Active profile display: needs a loadout switch
- #8 TASK-013: Switching state display: needs a loadout switch

### section:env-setup
- #291 Scripts and docs cleanup: done on `main` except the overseer parts, which are in draft #567

### No section label
- #290 Compose healthchecks, image pins and monitoring rules: the Authentik upgrade (draft #370) and a host check after the next deploy
- #452 Open WebUI single sign-on: owner decision (draft #539)

## Gaps without an issue

No open issue covers these. Checked against `main` on 2026-12-25. Open an issue
before working on one.

### Not built
- **Training jobs from the UI or API.** `POST /api/training/start`,
  `/api/training/stop` and `/api/training/export` answer 501, and the status route cannot say whether a job
  is running (`loadout-manager/api/training.py`).
- **Dataset upload.** The Datasets tab calls `/api/storage/upload`, which does not
  exist. It needs a decision on where files go and how large they may be.
- **Re-embedding a collection.** The Vectors tab calls `/api/vectors/re-embed`,
  which does not exist. It needs a decision on the model and its GPU memory. Both
  calls are listed in `loadout-manager/tests/test_ui_api_contract.py`, and were part
  of #243, which was closed without them.

### Wrong or incomplete
- **Packed samples in Axolotl.** Both files in `configs/axolotl/` set
  `sample_packing: true` without flash attention. The reviewer of #611 noted that
  the pinned Axolotl version warns that packed samples can then attend to each
  other. Not tested on a GPU.
- **Built-in loadouts that share a GPU without saying so.** `image-studio` overlaps
  `inference-pair-a` (GPUs 0 and 1) and `training-unsloth` (GPU 0), but neither
  side lists the other as incompatible. A switch stops the old loadout first, so
  they do not run together; the UI only fails to warn. Custom loadouts get this
  automatically. See
  [TASK-025-026-027](../docs/validation/TASK-025-026-027-loadout-gating.md).
- **Not in the backup.** `scripts/backup.sh` does not cover the `caddy-config`
  volume, `/data/notebooks` or `/data/datasets`. Whether it should is undecided.
- **GiB shown as GB.** `loadout-manager/api/gpu.py` divides by 1024³ and names the
  fields `_gb`. The VRAM gate is not affected.

### Needs a host check
- **`ai-auth` network warning** when the auth stack starts. See item 4 in
  [authentik-caddy-debug-handoff.md](../docs/authentik-caddy-debug-handoff.md).

### Deliberately not offered
These answer 501 by design and are not gaps: restoring a backup, changing the
backup schedule, updating the host's OS packages, and loading a LoRA into a
running vLLM. Each answer says what to do instead.

Smaller findings are marked "no issue" in the reports in
[docs/validation/](../docs/validation/).
