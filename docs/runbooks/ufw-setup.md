# Runbook: enable the host firewall (UFW)

**Script:** `scripts/setup-ufw.sh`  
**Tracks:** TASK-071 / issue #33 (UFW was never enabled; every listening port was reachable from the LAN)  
**Applies to:** the workstation host (`adapress`), run as root

## Read first

1. **Docker bypasses UFW.** Ports published by Docker (`ports: "3000:8080"`) are
   DNAT'd and traverse `FORWARD`/`DOCKER-USER`, not UFW's `INPUT` rules. Almost
   every service on this host is a container. Plain `ufw allow` / `ufw deny` rules
   do **not** restrict them. Use `--docker-user` (below) or the exposure remains.
2. **There is no default management network.** You must say where you administer
   the host from. The `10.10.10.0/24` network in older docs does not exist on this
   host (it is on `192.168.1.0/24`, see TASK-070).
3. **The script has not been run against the live workstation** (it was developed
   and tested offline against stubs). Treat the first `--apply` as a change window:
   keep a second SSH session and, if possible, console/BMC access open.

4. **Audit and access model.** `scripts/setup-ufw.sh --check [--allow-from CIDR]`
   is a read-only report (UFW state, expected rules, every port published in
   `docker/compose.*.yml`). The current direct-LAN access model and its known
   debt are in [../security/access-model.md](../security/access-model.md).

## Prerequisites

- `ufw` installed (`sudo apt install ufw`); the script will not install it.
- You know the source CIDR(s) you manage the host from, e.g. `192.168.1.0/24` or a
  single admin host `192.168.1.50`.
- If you run over SSH, run from a host **inside** those CIDRs. The script prints
  your client IP and refuses `--apply` if it is outside (override:
  `--allow-client-outside-mgmt`). See [the lockout guard](#the-lockout-guard).
- **Default deny blocks every host service that gets no rule**, not only the ones
  the script knows: file sharing (SMB, NFS), mDNS, anything you installed on the
  host yourself. List what listens and add your own `ufw allow` rules **before**
  `--apply`:

  ```bash
  sudo ss -ltnup | grep -vE '127\.0\.0\.|docker-proxy'
  ```

  Then add a rule for each one you need, for example SMB:

  ```bash
  sudo ufw allow from 192.168.1.0/24 to any port 445 proto tcp
  ```

- With `--docker-user`, loading the block **empties the `DOCKER-USER` chain**. Look
  at it first (`sudo iptables -S DOCKER-USER`) and note any rule that you or
  another tool put there: it will be gone.

## Before you start

Look at what is there, and keep a copy:

```bash
sudo ufw status verbose
sudo ufw show added
sudo ss -ltnup | grep -vE '127\.0\.0\.|docker-proxy'
ip -4 addr
df -h /etc/ufw
sudo iptables -S DOCKER-USER
sudo cp -a /etc/ufw "/etc/ufw.before-$(date +%Y%m%d-%H%M%S)"
```

## Procedure

```bash
# 0. Read-only snapshot of the current state
sudo scripts/setup-ufw.sh --status

# 1. Dry run (default). Prints every ufw command, changes nothing, no root needed.
scripts/setup-ufw.sh --allow-from 192.168.1.0/24 --docker-user
```

2. Review the dry run: management CIDRs, detected SSH port, the port list, the
   DOCKER-USER block. Edit `PORT_TABLE` in the script if a port is wrong.

**Automatic undo** for the first time, when `ufw status` says `inactive`. Arm it
right before step 3, because the time runs from this command: if you do not cancel
it within 10 minutes, it turns UFW off again and takes the script's jump out of
`DOCKER-USER`. Rules that others have in that chain stay. It goes on running if your
SSH session drops. Do not use it on a firewall that is already active: it would turn
that off too. Arming it again replaces a timer that is still running.

```bash
sudo sh -c 'pkill -F /run/ufw-undo.pid -f "ufw disable" 2>/dev/null; setsid nohup sh -c "sleep 600; ufw disable; iptables -D DOCKER-USER -j ufw-mgmt-docker" >/run/ufw-undo.log 2>&1 & echo $! >/run/ufw-undo.pid'
```

```bash
# 3. Apply, with a second SSH session open
sudo scripts/setup-ufw.sh --allow-from 192.168.1.0/24 --docker-user --apply
```

```bash
# 4. Verify
sudo ufw status verbose
sudo iptables -S DOCKER-USER
sudo iptables -S ufw-mgmt-docker
sudo scripts/setup-ufw.sh --status
```

### Afterwards

Open a **new** SSH session from where you administer the host. Then, in it:

```bash
sudo scripts/setup-ufw.sh --check --allow-from 192.168.1.0/24
```

`--check` changes nothing. It compares the rules in the files and the loaded rules
with what you name, and lists rules that come before the SSH allow, leftover rules
and rules open to any source. A rule that you keep open to everyone on purpose is
listed too, and `--check` then exits 1. Then, if you armed the automatic undo, cancel it:

```bash
sudo sh -c 'kill "$(cat /run/ufw-undo.pid)"'
sudo ufw status
```

`No such process` (or `No such file or directory`) from the cancel means that the
undo already ran or was never armed. If the status is `inactive`, the undo ran first: run the `--apply` command again.

Multiple networks: repeat `--allow-from`, or `UFW_MGMT_CIDRS=192.168.1.0/24,192.168.2.50`.
`sudo` drops exported variables, so write it on the same line, after `sudo`.

### The lockout guard

`sudo` removes `SSH_CONNECTION`, so the script also reads it from the processes
above it (up to the SSH server, through `sudo -i` and `su` too).

- **A plain SSH session** (`ssh`, then `sudo bash scripts/setup-ufw.sh`): `--apply`
  is refused when your address is outside every CIDR. When it is inside, other
  established SSH connections from outside are named in a warning (preview and
  `--apply`, at the top and again at the end) but do not stop the run.
- **A VS Code terminal** (Remote-SSH; forks such as Cursor are expected to behave
  the same): one server serves every window, so a terminal can carry the address of an earlier login. It is
  treated like tmux: `--apply` is refused while **any** established SSH connection is
  outside the CIDRs, and goes ahead when all are inside. Recognised by
  `VSCODE_IPC_HOOK_CLI` or `TERM_PROGRAM=vscode` in the environment.
- **tmux, screen, dtach, abduco, zellij**, `ssh localhost`, or a console: the address
  a shell carries there can be from an earlier login, so the script looks at every
  established SSH connection instead and refuses when **any** of them is outside,
  naming them. With no SSH connection at all (console/BMC) it goes ahead, unless the
  shell's own `SSH_CONNECTION` is an outside address.
- **mosh**: refused when the session was started from outside the CIDRs; otherwise
  judged like tmux.
- **`ss` missing or failing**: a plain SSH session from inside gets a warning and
  goes ahead (your own address is known). Where the connections would have decided
  (tmux, screen, mosh, VS Code, `ssh localhost`, a leftover `SSH_CONNECTION`) it is
  refused. A plain console gets a warning.

A container that connects to the host over SSH (Docker subnets, `172.16.0.0/12`)
counts as an outside connection, although the Docker-subnet rule would let it in.

A refusal changes nothing. Add the network with `--allow-from`, or pass
`--allow-client-outside-mgmt` if the named address is not yours (or you accept that
it cannot open new SSH sessions).

### When `--apply` stops before changing anything

It says which of these it is and what to do. The preview prints the same and ends
`(--apply would REFUSE here)`; without root it cannot read the existing rules.

- A `deny`, `reject` or `limit` rule that comes before the SSH allow for your
  network (ufw takes the first match). The `ufw delete` command is printed; for a
  `limit` rule also the `allow` to insert first.
- A management network, or a network of the host itself, overlaps the Docker
  subnets, which may reach every port. Set `UFW_DOCKER_SUBNETS`, use
  `--no-docker-subnets`, or pass `--allow-subnet-overlap` if that is intended.
- Less than 1 MB free where `/etc/ufw` is, or a ufw rule file that is not whole.
- The existing rules or the host's networks cannot be read.

After writing, the rule files are checked again (one that was not written whole is
put back), and `Done` is printed only when the loaded rules match the request. If
`ufw reload` fails, run `sudo ufw --force enable && sudo ufw reload`, then the script
again. If `/etc/ufw/ufw.conf` says `ENABLED=no`, run the
script again. If only loading
`DOCKER-USER` again is needed but the chain holds rules of others, it stops and
lists them.

### Leftover rules

Rules are not deleted on their own. The script names the rules it added earlier
that the request does not ask for, and rules open to any source. To delete its own:

```bash
sudo scripts/setup-ufw.sh --allow-from 192.168.1.50 --docker-user --remove-leftovers          # preview
sudo scripts/setup-ufw.sh --allow-from 192.168.1.50 --docker-user --remove-leftovers --apply
```

Give the same options as for a normal run. An SSH rule on a
port that was not found now is kept and named.

### What `--apply` does, in order

1. Allows SSH (port detected from the session, `sshd -T`, config files including
   `ListenAddress`, an active `ssh.socket` and live listeners; fallback 22) from each management CIDR, **then confirms the rule is
   present and stops if it cannot**.
2. Allows the Docker bridge subnets (`172.16.0.0/12`, override with
   `UFW_DOCKER_SUBNETS`, disable with `--no-docker-subnets`) so containers can
   still reach host-published ports through the host IP (Prometheus scraping
   node-exporter on the Docker gateway, loadout-manager asking Authentik on 9080,
   OpenHands reaching its sandboxes, ...). Without this those paths break under
   default-deny.
3. Allows each service port in `PORT_TABLE` from the management CIDRs.
4. `ufw default deny incoming` / `ufw default allow outgoing`.
5. With `--docker-user`: backs up `/etc/ufw/after.rules` to
   `after.rules.bak-<timestamp>` and adds/replaces a delimited block
   (`# BEGIN/END BETA-WORKSTATION UFW-DOCKER`) that hooks `DOCKER-USER`. New
   connections to published ports are dropped unless they come from a management
   CIDR or a Docker subnet, matched on the host port (`--ctorigdstport`).
   Loading the block empties `DOCKER-USER` first.
6. `ufw --force enable`, or `ufw reload` if already active and the block changed or
   the loaded rules differ from the request. Then compares the loaded rules again.

Re-running is safe: existing rules are skipped and the after.rules block is
replaced in place (no backup is taken when nothing changes).

### Editing the port list

`PORT_TABLE` at the top of `scripts/setup-ufw.sh`: one line per service,
`GROUP PORT PROTO SCOPE LABEL`. Commented lines are off: mostly services published
on `127.0.0.1` only (the model APIs, Qdrant, PostgreSQL, Langfuse, n8n, the
exporters, SearXNG, ...), reached through Caddy or from the host itself; the MCP
servers are not published at all. Containers reach each other by name on the Docker
networks, which these rules do not touch. The Docker-subnet rule is for what listens
on a host address, such as node-exporter on the Docker gateway. Port 5201 was seen
listening in TASK-071 but is defined in no compose file here; identify it before
allowing it. After editing, re-run with `--apply` and the same `--allow-from` and
`--docker-user` (without the latter the old block stays, removed ports included);
UFW rules for entries you removed are **not** deleted on their own: see
[Leftover rules](#leftover-rules).

## Verify from outside

From a machine **outside** the management CIDRs:

```bash
curl --max-time 5 http://<workstation-ip>:3000/   # must time out
```

From a machine inside them it must answer. Also check the Prometheus targets: the
node-exporter one is a container-to-host path (`host.docker.internal:9100`).

## Rollback

`ufw disable`, `ufw reload` and `ufw reset` do **not** remove the Docker rules that
are already loaded: published ports stay filtered until the `DOCKER-USER` chain is
flushed (or the host reboots; restarting Docker does not clear it).

Fastest, turns UFW off:

```bash
sudo ufw disable
sudo iptables -S DOCKER-USER
```

If that still shows `-j ufw-mgmt-docker`, flush the chain. This drops every rule in
it; an empty `DOCKER-USER` chain simply returns and Docker keeps working.

```bash
sudo iptables -F DOCKER-USER
```

Remove only the Docker block (keep UFW on for host processes), or go back to an
earlier version of it. Both ways below clear the chain **before** the reload: the
reload then loads what the file holds. Do not flush afterwards, that would open every
published port while UFW looks active. Published ports are unfiltered for the moment
between the two commands.

Restore a backup (the oldest one is from before the script first changed the file;
later ones hold an earlier block, which filters published ports again):

```bash
ls -l /etc/ufw/after.rules.bak-*
```

```bash
BACKUP=
# fill in BACKUP on the line above with one file from the list, then run
sudo cp -p "${BACKUP:?set BACKUP to a file from the list}" /etc/ufw/after.rules &&
  sudo iptables -F DOCKER-USER &&
  sudo ufw reload
```

or strip just the managed block:

```bash
sudo cp -p /etc/ufw/after.rules /etc/ufw/after.rules.before-strip &&
  sudo sed -i '/^# BEGIN BETA-WORKSTATION UFW-DOCKER/,/^# END BETA-WORKSTATION UFW-DOCKER/d' /etc/ufw/after.rules &&
  sudo iptables -F DOCKER-USER &&
  sudo ufw reload
```

Check the result: `-j ufw-mgmt-docker` shows if the file you restored holds a block,
and is gone otherwise:

```bash
sudo iptables -S DOCKER-USER
```

If the reload failed, or the jump is missing although the file holds a block, published
ports are open: fix the error and run `sudo ufw --force enable && sudo ufw reload`.

Remove all rules and reset to defaults (destructive; UFW is left disabled; it keeps
dated copies of its rule files in `/etc/ufw/`), then clear the Docker rules:

```bash
sudo ufw --force reset && sudo iptables -F DOCKER-USER
```

If locked out of SSH: use the console/BMC, then `sudo ufw disable`.

## Known limits / not verified

- IPv4 only. Docker does not publish IPv6 by default and the DOCKER-USER block does
  not touch `ip6tables`. An SSH client on IPv6 counts as outside the CIDRs.
- **Other IDE servers** that several logins share (JetBrains Gateway, for example)
  are not recognised: a terminal there may carry an older login's address, and
  `--apply` then only warns, naming your connection among the others. `--apply` does
  not pause, so read the preview run first, or apply from a plain `ssh` session.
- **An IDE opened in a browser** (code-server, VS Code tunnels) has no SSH connection
  of its own, so the guard cannot see where your browser is. Apply over `ssh` or from
  the console.
- The lockout guard can also be wrong about where you are with mosh from inside tmux
  or screen or after it has moved to another network, and with a way in that is not a
  direct SSH connection (a VPN's own SSH server, a tunnel that ends on this host).
  Keep the console/BMC at hand.
- The DOCKER-USER block follows the ufw-docker pattern but was **not exercised
  against a live Docker + UFW stack**. What this runbook says about reload, disable
  and the `DOCKER-USER` chain was seen with Ubuntu's ufw and iptables-nft in a
  scratch network namespace without Docker.
  The script syntax-checks the block with `iptables-restore --test` before writing it.
- Docker custom `default-address-pools` outside `172.16.0.0/12` (e.g. `10.x`,
  `192.168.x`) need `UFW_DOCKER_SUBNETS` set accordingly, or container-to-host
  traffic will be blocked.
- Allowing the Docker subnets lets any container reach any host port, including SSH.
  Containers are already trusted on this host (several mount the Docker socket),
  so this is a conscious trade-off rather than a new exposure; use
  `--no-docker-subnets` and per-port rules if you want it tighter.
- **SSH password authentication is still enabled** (TASK-071). It is out of scope
  here; restricting SSH to the management CIDRs narrows who can try, it does not
  replace key-only auth.
- BMC/IPMI hardening, Authentik/Caddy fixes (#50) and the `10.10.10.2`
  replacement (#51) are separate work.
