# Runbook: what to do when an alert fires

One section per alert rule in `configs/prometheus/alerts.yml`. Each rule's
`runbook_url` annotation links to its section here, and the ntfy, Discord and email
notifications print that link under the alert (`docs/runbooks/alert-notifications.md`).
The heading of each section is the alert name, exactly; `loadout-manager/tests/test_alert_runbooks.py`
fails when a rule has no section or its link points nowhere.

Each section says what the alert means, what to look at first (read-only), the
likely causes with their fix, and when to escalate. The commands run on the
workstation, from the repository checkout. Where to look:

| What | Where |
|---|---|
| Firing alerts, alert history, notification channels | Loadout Manager UI → Monitor → Alerts (`https://ai.local/loadout/#/monitor/alerts`) |
| GPUs, active loadout, service health, activity | Loadout Manager UI → Dashboard |
| Hotspots and resource history | Monitor → Overview; Grafana at `https://ai.local/grafana/` |
| Container logs | Monitor → Logs, or `docker logs --since 1h <container>` |
| Every service at once | `bash scripts/healthcheck.sh` (exit 0 = no failures) |
| Loadout state | `curl -s http://localhost:8800/status \| jq '{active_profile, switching, last_error, running_services}'` |
| Prometheus rules, alerts and targets | `http://localhost:9091/alerts`, `/rules`, `/targets` (loopback only) |

**Escalate** means: stop guessing and get help. For a hardware fault, the card or
board vendor's support (RMA); for anything else, an issue on the repository with the
output of `bash scripts/healthcheck.sh`, `nvidia-smi` and the relevant `docker logs`.
Read logs before sharing them: they can hold secrets. More background is in
[the troubleshooting runbook](../troubleshooting-runbook.md).

### Before you stop or re-activate a loadout

`/stop` (Dashboard → Stop All, or `curl -X POST http://localhost:8800/stop`) and
`/activate/<profile>` take down **every** GPU stack: inference, training and studio, on
all cards, not only the one that alerted. A training run ends, and the containers are
removed together with their logs. So first:

1. Note the active loadout: `curl -s http://localhost:8800/status | jq -r .active_profile`
   (`/stop` clears it).
2. Save the logs you may need:
   `docker logs <container> > ~/<container>-$(date +%F-%H%M).log 2>&1`.
3. If a training run is going, decide whether it may end now; when it saves
   checkpoints, it can resume from the last one.

The Activate button is disabled for the loadout that is already active: to restart
it, stop it, wait until `/status` shows `switching: false`, then activate it again.
With `LOADOUT_REQUIRE_AUTH=true` both calls need an admin API key
(`-H "Authorization: Bearer $LOADOUT_API_KEY"`). A process started by hand outside
these stacks is not stopped by either call.

---

## GPUHighTemperature

**Means:** a GPU has been above 83 °C for 2 minutes. The cards run at 82-86 °C under
full load, so a short visit is normal; a long one costs clock speed and card life.

**Check:**
```bash
nvidia-smi --query-gpu=index,temperature.gpu,fan.speed,utilization.gpu,power.draw --format=csv
nvidia-smi --query-gpu=index,clocks_throttle_reasons.hw_thermal_slowdown,clocks_throttle_reasons.sw_thermal_slowdown --format=csv
```
Dashboard → GPU status row shows the same per card.

**Causes and fix:** heavy sustained load (training, a long batch) with warm room
air, a slow or stopped fan, dust in the heatsink, blocked airflow between adjacent
cards. First improve airflow and let a planned job finish if the temperature holds;
stop the loadout only if it keeps climbing, after the steps in
[Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout)
(stopping ends a training run). Clean the cooler at the next shutdown. See "GPU Temperature Issues" in the troubleshooting runbook.

**Escalate:** if one card stays hot at idle or its fan reads 0 % while others spin:
a fan or cooler fault.

## GPUCriticalTemperature

**Means:** a GPU has been above 90 °C for 1 minute. The driver throttles hard and
will shut the card down if it keeps rising. While it fires, `GPUHighTemperature` and
`GPUThermalThrottling` for the same GPU are held back by Alertmanager.

**Check:** the same `nvidia-smi` queries as [GPUHighTemperature](#gpuhightemperature),
and whether the fan of that card spins.

**Causes and fix:** as for GPUHighTemperature, but act now: stop the GPU work
(Dashboard → Stop All; see
[Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout)),
then find the
cause before activating a loadout again. If the temperature does not fall with the
GPUs idle, shut the host down and let it cool.

**Escalate:** at once if it fires with the GPUs idle, or comes back right after
cooling down: cooling hardware fault.

## GPUVRAMCritical

**Means:** a GPU has had less than 1 GiB of free VRAM for 1 minute. The next
allocation on that card can fail with CUDA out of memory.

**Check:**
```bash
nvidia-smi --query-compute-apps=pid,used_memory,name --format=csv,noheader
nvidia-smi --query-gpu=index,memory.used,memory.total --format=csv
curl -s http://localhost:8800/status | jq '{active_profile, running_services}'
```

**Causes and fix:** two services on one card (a loadout plus something started by
hand, or whisper next to a vLLM on the same GPU), a `--gpu-memory-utilization` set too
high in `docker/compose.inference.yml`, a training run with too large a batch, or
memory left by a process that crashed. First stop the process that does not belong
to the active loadout (its PID is in the query above; `docker ps` shows whether it is a
container): a loadout activation does not stop it, and its VRAM check then fails. If
the loadout's own services are what fills the card, stop and re-activate the loadout,
after the steps in
[Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout). See "GPU Out of Memory
(CUDA OOM)" in the troubleshooting runbook.

**Escalate:** if VRAM stays used with no process listed by `nvidia-smi`: a driver
problem that needs a GPU reset or reboot.

## GPUThermalThrottling

**Means:** the GPU's clocks have been cut because of heat for 5 minutes (the DCGM
thermal-violation counter keeps rising). Work still runs, slower.

**Check:** the `clocks_throttle_reasons` query under
[GPUHighTemperature](#gpuhightemperature); `Active` means throttled now.

**Causes and fix:** the same as GPUHighTemperature: load, airflow, fans, dust. Power
capping is not this alert (230 W at full load is normal for the A5500).

**Escalate:** when a card throttles while its neighbours under the same load do not.

## GPUXidError

**Means:** the NVIDIA driver reported a new XID error on a GPU in the last 15
minutes. The alert names the GPU's index and the code. It does not fire for the
same code twice in a row, or for an error that is already there at the first
sample after a long gap in the metrics, so read `dmesg` for those. A second,
different code resolves the first alert and raises its own, although nothing was
fixed. XIDs range from an application fault (13, 31, 43) to a card that fell off
the bus (79) or a memory fault (48, 63, 64, 94, 95).

**Check:**
```bash
sudo dmesg -T | grep -i xid | tail -20    # the code, the GPU (PCI address) and the process
nvidia-smi                                 # a card missing or showing ERR! is serious
docker ps --filter health=unhealthy
```

**Causes and fix:** 13/31/43 are usually the application (a crashed vLLM or
trainer): read its `docker logs`, re-activate the loadout. 79 (fallen off the bus),
48 and 94/95 (memory) are hardware or power: stop the GPU work and reboot; check
[GPUECCDoublebitError](#gpueccdoublebiterror) and [GPURowRemapFailure](#gpurowremapfailure).
Look the code up in NVIDIA's XID catalog.

If the dashboard's GPU cards say "the NVIDIA driver does not answer", a call to the
driver hangs. `nvidia-smi` on the host then usually hangs as well (stop it with
Ctrl-C), and `dmesg` tells why. The dashboard recovers by itself once the driver
answers; if it does not, reboot the host. Until then a loadout that needs GPUs
cannot be activated.

**Escalate:** XID 79, 48, 64, 95, or any XID that repeats after a reboot.

## GPUECCDoublebitError

**Means:** a GPU's memory had a double-bit (uncorrectable) ECC error since the driver
loaded. Data in VRAM was corrupted: results from that card are not to be trusted.

**Check:**
```bash
nvidia-smi -q -d ECC -i <gpu>
nvidia-smi -q -d ROW_REMAPPER -i <gpu>
sudo dmesg -T | grep -i xid | tail
```

**Causes and fix:** failing VRAM. Stop the work using that card. `/stop` stops all
cards, not only this one (see
[Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout));
keep the card out of the loadouts until it is checked. A reboot resets the volatile counter and
applies a pending row remap; if the errors come back, the card is failing. The
counter only exists with ECC on (`docs/runbooks/dcgm-counters.md`).

**Escalate:** always: hardware fault, plan an RMA. Do not run training on that card
until it is replaced.

## GPURowRemapFailure

**Means:** the GPU could not replace a faulty VRAM row with a spare (none left, or
the remap failed). The card cannot repair its memory any more.

**Check:**
```bash
nvidia-smi -q -d ROW_REMAPPER -i <gpu>
nvidia-smi -q -d ECC -i <gpu>
```

**Causes and fix:** worn or failing VRAM. Stop the work using that card (`/stop`
stops all cards: see
[Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout))
and keep it out of the loadouts until it is replaced.

**Escalate:** always: replace the card.

## GPUUncorrectableRemappedRows

**Means:** in the last hour the GPU remapped a VRAM row after an uncorrectable
error. The card has a spare row in place, but the remap only takes effect at the
next GPU reset.

**Check:**
```bash
nvidia-smi -q -d ROW_REMAPPER -i <gpu>    # "Pending: Yes" = a reset is needed
```

**Causes and fix:** a VRAM fault that the card handled. Reset the GPU or reboot the
host when its work allows, then check that `Pending` reads `No` and the count does not
keep rising.

**Escalate:** if it happens again on the same card, or together with
[GPURowRemapFailure](#gpurowremapfailure).

## NVLinkErrors

**Means:** NVLink CRC/FLIT errors rose in the last 15 minutes: the link between a
GPU pair is retransmitting. Multi-GPU work (tensor-parallel vLLM, training) slows
down or fails with NCCL errors.

**Check:**
```bash
bash scripts/check-nvlink.sh                 # exit 0 when every link is up
nvidia-smi nvlink --errorcounters -i <gpu>
```

**Causes and fix:** a loose or dirty NVLink bridge, heat (check
[GPUThermalThrottling](#gputhermalthrottling)), or a failing link. Power the host off,
reseat the bridge, power on and watch the counters. "NVLink Issues" in the
troubleshooting runbook has the NCCL fallback (`NCCL_P2P_DISABLE=1`).

**Escalate:** if the errors return after reseating the bridge, or a link stays down.

## CPUHighTemperature

**Means:** a CPU sensor (`k10temp` on the Threadripper, `coretemp` on Intel) has
been above 85 °C for 5 minutes.

**Check:**
```bash
sensors                                    # lm-sensors, if installed
uptime; top -b -o %CPU -n 1 | head -20
```
Monitor → Overview shows CPU load and its history.

**Causes and fix:** sustained CPU load (data preprocessing, a build, a runaway
container: `docker stats --no-stream`), a CPU fan or pump fault, dust. Stop the heavy
job; check the cooler.

**Escalate:** if it is hot with low load: cooler or pump failure.

## SystemHighLoad

**Means:** the 5-minute load average has been above the number of CPUs for 5
minutes. Processes wait for CPU or for disk I/O (I/O wait counts in the load too).

**Check:**
```bash
uptime
top -b -o %CPU -n 1 | head -20
docker stats --no-stream
vmstat 1 5                                 # a high "wa" column = waiting for disk
```

**Causes and fix:** a container using all cores (tokenising a dataset, a build), a
backup compressing archives, a process stuck in disk I/O on a full or slow disk
(see [FilesystemCritical](#filesystemcritical)). Let a planned job finish; stop or
limit one that is not.

**Escalate:** if the load is high with nothing busy in `top`: processes stuck in
I/O (state `D`), which points at a disk or mount problem.

## SystemMemoryLow

**Means:** less than 10 % of the host's RAM has been available for 3 minutes. Next
comes swapping, then the kernel's OOM killer, which picks a process to kill.

**Check:**
```bash
free -h
docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}' | sort -k2 -h
sudo dmesg -T | grep -i -E 'out of memory|oom' | tail
```

**Causes and fix:** a training run with many data-loader workers, a model loaded
into RAM (CPU offload), a leaking container. Stop or restart the container that
grew (`docker restart <container>`, or Tools → Restart), unless it is a trainer
(the run ends) or a database (let its clients finish first).

**Escalate:** if the OOM killer has already killed loadout-manager, a database or
Docker itself, or memory grows again after every restart.

## FilesystemCritical

**Means:** an ext4/xfs filesystem has been more than 90 % full for 2 minutes. At 100 %
databases, Prometheus and Docker stop writing, and backups fail. Full is what is not
available: the blocks reserved for root count as used, so the `Use%` of `df` reads a
little lower (about 89.5 % at the threshold with ext4's default 5 % reserve).

**Check:**
```bash
df -h
sudo du -xsh /data/* /var/lib/docker 2>/dev/null | sort -rh | head
docker system df
```

**Causes and fix:** models, checkpoints and outputs under `/data`, old Docker images
and build cache, backup runs under `/data/backups`. "Disk Full" in the troubleshooting
runbook lists what is safe to remove and how. Remove only what you can download or
rebuild again.

**Escalate:** if `df` shows space but writes still fail (inodes: `df -i`), or the
filesystem reports errors in `dmesg`.

## NetworkInterfaceDown

**Means:** a physical network interface (`device` label: `en*`, `eth*`, `wl*`, `ww*`,
`ib*` or `bond*`) that was up in the last 7 days has been down for 2 minutes. A
port that has not been up in that time does not alert, and virtual interfaces
(Docker, VPN, bridges) never do. A port that was up before a reboot and comes back
unplugged does alert. The alert clears 7 days after the link was last up even if it
is still down. The long window keeps a fault over a weekend from being reported as
resolved; the cost is that a port unplugged on purpose alerts for up to 7 days.

**Check:**
```bash
ip -br link
ip -br addr
```

**Causes and fix:** an unplugged or faulty cable, or a switch port down: reseat the
cable and check the switch. If the link was taken down on purpose, silence the alert
or wait: it clears by itself within 7 days.

**Escalate:** if the link stays down with a known-good cable and port: the NIC.

## ServiceDown

**Means:** Prometheus has not been able to scrape an always-on target (`job` label)
for 1 minute: the container is stopped, crash-looping or not answering on its
metrics port. The job is not always the container name: `gpu-dcgm` is
`dcgm-exporter`, `node-metrics` is `node-exporter`, `docker-containers` is `cadvisor`
(`configs/prometheus/prometheus.yml`; [metrics.md](metrics.md) lists every job,
and says why `caddy` and `minio` can be absent). While `loadout-manager` is down no alert
notification leaves the host: check Prometheus `http://localhost:9091/alerts`.

**Check:**
```bash
docker ps -a --filter name=<container>
docker logs --since 1h <container> 2>&1 | tail -50
bash scripts/healthcheck.sh
```
Prometheus `http://localhost:9091/targets` shows the scrape error for the job.

**Causes and fix:** the container stopped or keeps restarting (its log says why), or
it runs but not on the network or port in `configs/prometheus/prometheus.yml`. Start
it again with its compose file (`docker compose -f docker/compose.<stack>.yml up -d
<service>`) or Tools → Restart. For `loadout-manager`, the backup alerts go quiet
while it is down. "Prometheus Not Scraping Targets" in the troubleshooting runbook
has more.

**Escalate:** if it will not stay up after a restart and the log shows no cause.

## ProfileServiceDown

**Means:** a GPU service that the active loadout should be running (`service` label,
profile in `profile`) has not answered a scrape for 10 minutes. That is longer than a
large model takes to load.

**Check:**
```bash
curl -s http://localhost:8800/status | jq '{active_profile, switching, last_error, running_services}'
docker ps -a --filter name=<service>
docker logs --since 1h <service> 2>&1 | tail -50
nvidia-smi
```

**Causes and fix:** vLLM failed to load the model (out of memory, a missing or wrong
model directory, a bad flag), or the container exited. The log says which. Fix the
cause, then stop the loadout and activate it again (the Activate button is disabled
for the active loadout); see
[Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout). For out of memory, see
[GPUVRAMCritical](#gpuvramcritical).

**Escalate:** if the same profile fails again after a clean activate with the
model files in place.

## HighScrapeFail

**Means:** Prometheus has been rejecting more than 0.1 scraped samples per second for
5 minutes (sample or body size limit, out-of-order, out-of-bounds or duplicate
timestamps). Some metrics are missing, so other alerts can miss.

**Check:**
```bash
docker logs --since 1h prometheus 2>&1 | grep -iE 'sample|out of order|out of bounds|duplicate' | tail
```
Prometheus `http://localhost:9091/targets` shows which target has the error.

**Causes and fix:** an exporter that sends the same series twice or with timestamps
in the past (often after a clock jump: check `timedatectl`), or a target that grew
past a scrape limit. Restart the exporter named in the log; fix the host clock.

**Escalate:** if it continues after restarting the exporter.

## vLLMHighLatency

**Means:** for 5 minutes the 95th percentile of the time requests waited in a vLLM
queue has been above 10 s. The server has more requests than it can run at once.
Long generations alone do not fire it.

**Check:**
```bash
docker logs --since 15m <vllm-container> 2>&1 | grep -iE 'running|waiting|preempt' | tail
nvidia-smi --query-gpu=index,utilization.gpu,memory.used --format=csv
```

**Causes and fix:** many concurrent clients (agents, a batch job, n8n workflows), very
long prompts, or a KV cache too small (see [vLLMKVCacheHigh](#vllmkvcachehigh)). Slow
down or spread the clients, or use a loadout with more GPUs for the model.

**Escalate:** if it fires with a single client: the server is not performing as it
should; compare with the model's usual throughput.

## vLLMKVCacheHigh

**Means:** a vLLM server's KV cache has been more than 95 % used for 10 minutes. New
requests wait, running ones may be preempted and recomputed.

**Check:**
```bash
docker logs --since 15m <vllm-container> 2>&1 | grep -iE 'preempt|kv cache|waiting' | tail
```

**Causes and fix:** many long-context requests at once. Reduce concurrent long
requests, lower `--max-model-len` or give vLLM more memory or GPUs for this model in
`docker/compose.inference.yml`, then re-activate the loadout. See
[vLLMHighLatency](#vllmhighlatency).

**Escalate:** not normally: this is capacity, not a fault.

## GPUPressure

**Means:** a GPU has averaged more than 95 % utilization for 30 minutes. Severity
`info`: during training or a batch run this is what should happen.

**Check:** Dashboard → GPU status row, and whether a training run or batch job is
meant to be running.

**Causes and fix:** none if the work is planned. If nothing should be running, find
the process with `nvidia-smi --query-compute-apps=pid,used_memory,name --format=csv`
and stop it.

**Escalate:** no.

## LoadoutServiceDegraded

**Means:** a service is running but cannot do its job, as loadout-manager sees it:
whisper's model did not load, a vLLM server does not list its model on `/v1/models`,
or piper returns no audio, for 5 minutes. The `service` label is the container.

**Check:**
```bash
docker logs --since 1h <service> 2>&1 | grep -iE 'error|cuda|memory' | tail
curl -s http://localhost:8800/status | jq '.running_services'
```
Dashboard → Service health shows the service's status detail.

**Causes and fix:** a model that failed to load (wrong name, missing files, out of
GPU memory), a crash loop, or a hung server. The troubleshooting runbook has a
section for each: "Speech-to-text fails or whisper shows degraded" and "A vLLM
service or piper shows degraded". For whisper or piper, `docker restart <service>`
clears a hang; a vLLM service is not restarted on its own (the GPUs are shared), so
stop and re-activate the loadout instead
([Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout)).
A load failure needs its cause fixed first.

**Escalate:** if the model loads and works by hand but the service still reports
degraded.

## ContainerRestartLoop

**Means:** Docker's restart policy has restarted a container (`name` label) 3 or more
times in the last hour, the last time less than 20 minutes ago. A manual start,
`docker restart` or a recreate does not count.

**Check:**
```bash
docker ps -a --filter name=<name>
docker inspect -f 'restarts={{.RestartCount}} status={{.State.Status}} exit={{.State.ExitCode}} oom={{.State.OOMKilled}}' <name>
docker logs --since 1h <name> 2>&1 | tail -50
```

**Causes and fix:** the log usually names the cause: a bad setting or secret, a missing
model or file, a port already taken, a database it cannot reach, or out of memory (see
[ContainerOOMKilled](#containeroomkilled)). Fix it, then start the service again. To
stop the loop meanwhile, `docker stop <name>`; for a GPU service of the active loadout,
stop the loadout instead
([Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout)).
Right after a boot, a service can restart many times while its database comes up: if
it is healthy now and its log shows only that, there is nothing to do, and the alert
clears 20 minutes after the last restart.

**Limits:** a loop that restarts every 20 to 30 minutes makes the alert come and go,
and one slower than that never raises it. Restarts from before Prometheus first saw the
container are not counted.

**Escalate:** if it keeps restarting and the log shows no cause.

## ContainerOOMKilled

**Means:** in the last 15 minutes Docker sent an `oom` event for a container (`name`
label), or cAdvisor counted a kill in it: the kernel killed one of its processes for
lack of memory. That may have been the main process, and the container is then usually
running again already, or a child, and it ran on. The alert clears by itself after 15
minutes; that does not mean the service recovered. This is host memory, not GPU memory
(for that see [GPUVRAMCritical](#gpuvramcritical)).

It does not catch every kill: not one while loadout-manager was down, nor one that
neither Docker nor cAdvisor reports. [HostOOMKill](#hostoomkill) counts them all.

**Check:**
```bash
docker inspect -f 'status={{.State.Status}} oom={{.State.OOMKilled}} limit={{.HostConfig.Memory}} restarts={{.RestartCount}}' <name>
journalctl -k --since '1 hour ago' | grep -iE 'out of memory|oom-kill'
free -h
```
`oom=false` proves nothing: Docker clears it when the container starts again.

**Causes and fix:** a `limit` above 0 is the container's own `mem_limit` in its compose
file: it was reached, so reduce the work (a smaller page, batch or input) or raise the
limit. With no limit the host itself ran out: see [SystemMemoryLow](#systemmemorylow).
Then start the container again if it did not come back.

**Escalate:** if it is killed again with memory free on the host and no limit set.

## HostOOMKill

**Means:** the kernel's OOM killer killed at least one process on the host in the last
15 minutes, in a container or outside one. When Docker or cAdvisor reports a
container's kill, [ContainerOOMKilled](#containeroomkilled) fires too and names it.
Neither is certain to, so this alert alone does not mean that no container was hit:
check the log.

**Check:**
```bash
journalctl -k --since '1 hour ago' | grep -iE 'killed process|oom-kill'
free -h
ps -eo pid,rss,comm --sort=-rss | head
```
The `oom-kill:` line names the cgroup (`task_memcg`); `docker-<id>.scope` there is a
container (`docker ps --no-trunc | grep <id>`).

**Causes and fix:** the host ran out of memory (stop what is using it: training,
converting or downloading a model, a stray process), or one container or systemd unit
hit its own memory limit.

**Escalate:** if kills continue with memory free.

## ContainerStateNoData

**Means:** for 15 minutes loadout-manager has not been able to read the containers or
follow their `oom` events from Docker, or it is up but exports no container metrics at
all. Restart loops or out-of-memory containers go unreported meanwhile.

**Check:**
```bash
curl -s http://localhost:8800/metrics | grep -E '^loadout_container_(state|oom_events)_available'
docker logs --since 1h loadout-manager 2>&1 | grep -i 'container' | tail
```

**Causes and fix:** `0` means Docker did not answer (`state`: restart counts,
`oom_events`: the event stream): check
`systemctl status docker` and the log line. No line at all means loadout-manager is an
older build. Its code is a bind mount, so a plain `up -d` keeps the old process
running: check that `/status` shows `switching: false`, then
`docker compose -f docker/compose.loadout.yml up -d --force-recreate loadout-manager`.

**Escalate:** if Docker answers on the host and the log still shows that it cannot be
read.

## BackupLastRunFailed

**Means:** the last finished backup run failed or stopped before the end (for 5
minutes).

**Check:**
```bash
journalctl -u ai-workstation-backup -n 50 --no-pager
curl -s http://localhost:8800/metrics | grep '^loadout_backup'
sudo ls -lt /data/backups | head          # the run's MANIFEST.txt lists what failed
```
Settings → Backups shows the same verdict.

**Causes and fix:** a container or volume that could not be archived, or a disk
that filled up during the run ([FilesystemCritical](#filesystemcritical)). Fix
the cause named under `## FAILED` in the run's `MANIFEST.txt`, then start a run:
`sudo systemctl start ai-workstation-backup.service`. "Backup alerts" in the
troubleshooting runbook has more.

If `minio-sync` is the only name under `## FAILED`, the local backup is complete and
only its copy in MinIO is missing or incomplete. The run's log says why:
- MinIO is not running: `docker compose -f docker/compose.storage.yml up -d minio`.
- The login to MinIO failed: `bash scripts/setup-minio-buckets.sh --check` shows why.
- The `backups` bucket is missing: `bash scripts/setup-minio-buckets.sh` creates it (and
  the 90-day expiry on `outputs`, if that bucket has no expiry rule).
- Uploads failed: look for a full disk ([FilesystemCritical](#filesystemcritical)) and at
  `docker logs --since 24h minio`.

**Escalate:** if two runs in a row fail for a reason you cannot fix.

## BackupOverdue

**Means:** no backup run has succeeded for more than 26 hours, or none of the runs on
disk ever succeeded (for 5 minutes).

**Check:**
```bash
systemctl list-timers ai-workstation-backup.timer --no-pager   # no line: stopped or not installed
journalctl -u ai-workstation-backup -n 50 --no-pager
```

**Causes and fix:** a run that stopped before it made its directory: Docker not
reachable, or too little free space at the start
([FilesystemCritical](#filesystemcritical)). It leaves no `MANIFEST.txt`; only
`journalctl -u ai-workstation-backup` says why. Or the timer was stopped (e.g. after
maintenance): start it with
`sudo systemctl start ai-workstation-backup.timer`; not installed:
`sudo bash scripts/install-backup-timer.sh`. Runs that keep failing: see
[BackupLastRunFailed](#backuplastrunfailed). A run that ended more than 5 minutes
in the future (written while the host clock was ahead) does not count: Settings >
Backups lists it as "dated in the future", and the loadout-manager log names it.
Fix the clock (`timedatectl`); such a run is kept, delete it by hand if unwanted.

**Escalate:** if the timer runs and the runs still do not succeed after the fixes
above.

## BackupNoData

**Means:** loadout-manager found no finished backup run under `/data/backups`, or it
is up but exports no backup metrics at all, so nothing shows that the data is backed
up (for 15 minutes).

**Check:**
```bash
curl -s http://localhost:8800/metrics | grep '^loadout_backup'
systemctl list-timers ai-workstation-backup.timer --no-pager
docker logs --since 1h loadout-manager 2>&1 | grep -i backup | tail
```

**Causes and fix:** backups never ran (install the timer:
`sudo bash scripts/install-backup-timer.sh`), `/data/backups` is not mounted into
loadout-manager or not readable, or loadout-manager is an older build without the
backup metrics. Its code is a bind mount, so a plain `up -d` keeps the old process
running: check that `/status` shows `switching: false`, then
`docker compose -f docker/compose.loadout.yml up -d --force-recreate loadout-manager`.

**Escalate:** if runs exist under `/data/backups` and loadout-manager still reports
none.

## ScheduledSwitchFailed

**Means:** in the last 12 hours a scheduled loadout switch ended without its
containers started: it was refused (unknown loadout, the VRAM or compatibility gate,
or a switch or rotation already running), could not be started because of an error,
started and failed, or was interrupted because loadout-manager restarted during the
switch. The alert stays up for 12 hours after the last failure, even if a later
scheduled switch succeeded, and then resolves on its own; check `/status` for what
runs now. The entry is not retried and runs again at its next scheduled time, so
until you act the loadout that should be running may not be.

A second failure while the alert is up sends no message of its own: it shows in the
alert's repeat notification, up to 4 hours later (`repeat_interval`), and in
`GET /schedule`.

**Check:**
```bash
curl -s http://localhost:8800/schedule | jq '.schedule[] | select(.last_status == "failed") | {id, profile, time, last_error, last_run}'
curl -s http://localhost:8800/status | jq '{active_profile, switching, last_error}'
curl -s http://localhost:8800/metrics | grep '^loadout_scheduled_switch'
docker logs --since 13h loadout-manager 2>&1 | grep -E 'Schedule |switch' | tail -30
```
`last_error` says why; `last_run` is a Unix time. A run that counts as a success
only started the containers: whether they became healthy is in the Activity feed
and in `health` of `/status`
([how a switch ended](../security-api-access.md#how-a-switch-or-stop-ended)). With `LOADOUT_REQUIRE_AUTH=true`
add `-H "Authorization: Bearer $LOADOUT_API_KEY"` to the `/schedule` call.

**Causes and fix:**
- `unknown profile '…'`: the loadout was renamed or deleted after the entry was
  made, or it is left out; `problems` on the entry in `GET /schedule` says which.
  Repair the loadout, or delete the entry (`DELETE /schedule/<id>`) and add one for
  the loadout that exists now.
- `refused: …` (for example not enough free VRAM, an incompatible loadout, an
  invalid environment, or a switch, Stop, secret rotation or update in progress):
  the reason says which. Most often something else held the GPUs or the switch slot
  at that minute: check for a process outside the loadouts (`nvidia-smi`) or another
  entry at the same time, and move one of them.
- `not started (…)` or a switch error: read the loadout-manager log at `last_run`,
  then the logs of the containers the loadout starts. Fix the cause and start the
  loadout by hand ([Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout))
  if it should be running now.
- `interrupted: loadout-manager restarted during the switch`: the container was
  restarted or recreated (a deploy, a crash, a host reboot) while the switch ran.
  Find out why in `docker ps -a` and the log, then start the loadout by hand if it
  should be running. A clean stop and a hard kill are counted the same way: by the
  new loadout-manager, about 30 seconds after it is back, once Prometheus has
  scraped it, so the alert comes after the restart, not before it. The Activity
  feed names the entry's loadout and time, and the run is
  [not started again](../security-api-access.md#a-scheduled-switch-is-not-started-twice).

**Not seen by this alert:** a failure in the seconds between a start of
loadout-manager and its first scrape, or just before it stops; and a switch whose
minute passed while loadout-manager was down, which is not run and not counted.
`GET /schedule` shows both: `last_run` for the first kind, `last_missed` for the
second, which the Activity feed also reports
([missed runs](../security-api-access.md#a-missed-scheduled-switch-is-reported-not-run-late)).

**Escalate:** if the same entry fails on consecutive runs for a reason you cannot fix.

## ScheduleFileUnusable

**Means:** for 5 minutes loadout-manager has not been able to use its schedule file
(`/data/loadout-manager/schedule.json`), so **no scheduled switch runs**, not even
the entries that are fine: with one of them missing, the wrong loadout could be left
up. `GET /schedule` answers 503 and the file is not changed. The Activity feed says
what is wrong (the newest line counts)
([details](../security-api-access.md#a-schedule-file-that-cannot-be-used)).

**Check:**
```bash
curl -s 'http://localhost:8800/api/activity?n=500' | jq -r '.events[].detail | select(startswith("the switch schedule file"))'
ls -l /data/loadout-manager/schedule.json
sudo jq . /data/loadout-manager/schedule.json
docker logs --since 1h loadout-manager 2>&1 | grep 'schedule file' | tail -5
```

Keep the damaged file before you change it:
```bash
sudo cp -p /data/loadout-manager/schedule.json "/data/loadout-manager/schedule.json.damaged-$(date +%F-%H%M%S)"
```

**Causes and fix:**
- `entry number N cannot be used`: the Nth entry (counted from 1) has no `id`,
  `profile` or `time` as text, has `days` that is not a list, or holds a value the
  app cannot send back. Correct or remove that entry.
- `it is not a list of schedule entries`: the file is cut short, is not JSON, or
  holds something else than a list. Repair it, or take it from a backup (below).
- `it cannot be read`: the host or the permissions. `ls -l`, `dmesg`, free space.

To take only this file from a backup, pick a run from before the damage:
```bash
sudo ls /data/backups
RUN=YYYYmmdd-HHMMSS      # one of the names listed
sudo tar xzOf /data/backups/$RUN/loadout-manager.tar.gz ./schedule.json > ~/schedule.json
jq . ~/schedule.json     # look: are these the entries you expect?
```
If they are, copy it into place. The chain stops before the copy if the
extraction left no entries, and `cp` onto the existing file keeps its owner and
mode:
```bash
test -s ~/schedule.json && jq -e 'type == "array" and length > 0' ~/schedule.json \
  && sudo cp ~/schedule.json /data/loadout-manager/schedule.json && rm ~/schedule.json
```
The entries are as they were at that run: remove any that you have deleted since.
If the Activity feed already said that the file is empty or can be used again, and
the entries are wrong, run `docker restart loadout-manager` after copying (not while `/status`
shows a switch running): a file it has read is not read again.

The file is read again about every 30 seconds, so a repaired one needs no restart:
the Activity feed then says it can be used again, and the alert resolves. To start
over without the entries, move the file away and add them again. A switch that came
due meanwhile is not run late: start the loadout by hand if it should be running
([Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout)).

**Escalate:** if the file reads fine by hand and the alert stays.

## SwitchInterrupted

**Means:** loadout-manager (or the machine) restarted in the middle of a loadout
switch or a Stop. At its start the manager recorded what was running then. It
started, stopped and removed nothing, so no loadout may be active, or one that is
only partly started. The alert stays until the next successful switch or a Stop,
also over further restarts.

With no loadout recorded as active, [ProfileServiceDown](#profileservicedown) has
nothing to watch: this alert is what says that the machine may be sitting idle.

**Check:**
```bash
curl -s http://localhost:8800/status | jq '{active_profile, running_services, switch_interrupted, last_error}'
docker ps --format '{{.Names}}\t{{.Status}}'
```
`switch_interrupted` has the switch (`from`, `to`; `to` is null for a Stop), when
it began (`started`, a Unix time), the loadout recorded since (`loadout`) and its
services that did not run then (`not_running`). With `boot_restore` set, the
restart came while that loadout was being taken down, and `scripts/start-all.sh`
starts it again at a boot.

**Fix:** press **Stop All** (or `curl -X POST http://localhost:8800/stop`), then
activate the loadout you want
([Before you stop or re-activate a loadout](#before-you-stop-or-re-activate-a-loadout)).
With `LOADOUT_REQUIRE_AUTH=true` add `-H "Authorization: Bearer $LOADOUT_API_KEY"`
to the POST.

**Escalate:** if it happens without a deploy, a reboot or a power cut, find out why
loadout-manager restarted: `docker logs --since 1h loadout-manager`.

## AlertmanagerNotificationsFailing

**Means:** for 15 minutes Alertmanager has kept failing to send notifications of one
kind (`integration` label: `webhook` is the in-app channel, plus any you added), so
alerts may not reach you. This alert goes through Alertmanager too: with only the
in-app channel configured, look at `http://localhost:9091/alerts`. Failures in what
loadout-manager forwards on (ntfy, Discord, email) are not counted here.

**Check:**
```bash
docker logs --since 1h alertmanager 2>&1 | grep -i 'notify' | tail
docker ps --filter name=loadout-manager
```

**Causes and fix:** for `webhook`, loadout-manager is down or not answering (start or
restart it), or it rejects the token: `ALERTMANAGER_WEBHOOK_TOKEN` in `docker/.env`
changed and one of the two containers still has the old one (recreate both;
loadout-manager only when `/status` shows `switching: false`). For an added channel, a wrong URL or credential, or the service or network is unreachable.

**Escalate:** if the log shows no cause and sends still fail after those fixes.

## AlertmanagerConfigReloadFailed

**Means:** Alertmanager could not load its config file on the last reload, for 5
minutes. It keeps running with the previous config, so the last edit has no effect.

**Check:**
```bash
docker logs --since 1h alertmanager 2>&1 | grep -iE 'config|reload' | tail
docker exec alertmanager amtool check-config /etc/alertmanager/alertmanager.yml
```

**Causes and fix:** a syntax or value error in the live config under
`/data/loadout-manager/alertmanager/`. Correct it
([configs/alertmanager/README.md](../../configs/alertmanager/README.md)), then
`curl -X POST http://localhost:9093/-/reload`.

**Escalate:** if `amtool` accepts the file and the reload still fails.
