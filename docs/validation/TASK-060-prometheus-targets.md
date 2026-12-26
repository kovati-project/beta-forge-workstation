# TASK-060 — Validate Prometheus is scraping all targets successfully

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #28

## Current status (2026-12-25)

Line numbers are `configs/prometheus/prometheus.yml` at `eb62b903` unless another file is
named. The "Resolution" and "Alert rules" sections below were merged on 2026-10-11 without
a PR (branch `fix/prometheus-scrape-targets`, commit `c86e8816`, and branch
`fix/alert-rules-real-metrics`); the "Follow-up" section came to main in #106.

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| 7 targets DOWN: scraped at `10.10.10.2` | Fixed in code; **needs a host check** | `c86e8816`, #106 | every job uses a container name and container port (comment 16-37, jobs 41-192); no `10.10.10.2` in `configs/` |
| loadout-manager had no Prometheus endpoint; `host.docker.internal` failed | Fixed | #106 (commits `ffa7aaf3`, `aaa78c06`) | `loadout-manager/main.py` 2140 `GET /metrics`; scraped at `loadout-manager:8800` on `ai-workstation` (70-82), not through the host. Test: `test_prometheus_metrics.py` |
| ollama, comfyui, open-webui serve no `/metrics` | Fixed (jobs removed) | #106 (commit `aaa78c06`) | 178-184; cadvisor covers their liveness. There is no Ollama service in `docker/compose.*.yml` any more |
| `ServiceDown` firing for profile-gated vLLM jobs | Fixed | #106 (commit `aaa78c06`) | `configs/prometheus/alerts.yml` 256-257 `up{profile_gated!="true"}`; `ProfileServiceDown` 281-288. Test: `configs/prometheus/tests/alerts_test.yml` 229 on, CI job `promtool` |
| `NVLinkErrors` needs a custom counters CSV | Fixed in code; **needs a host check** | #345 (#290) | `configs/dcgm/counters.csv` 54, mounted in `docker/compose.monitoring.yml` 127-132; rule `alerts.yml` 154-155 |
| `GPUECCDoublebitError` needs a counters CSV | Fixed in code; **needs a host check** (ECC must be on on the card) | #345 (#290) | `counters.csv` 44; rule `alerts.yml` 106-113 |
| `NetworkInterfaceDown` device regex unverified | **Still open**: still the guess `eth0\|eno1`, needs `ip -br link` on the host (#290, open) | - | `alerts.yml` 231-238 |
| UFW note: allow the docker bridge to host port 8800 | Fixed; no longer applies | #106 | loadout-manager is scraped on the compose network, not on a host port |
| Live result: always-on targets UP, only the active profile's gated jobs UP | **Needs a host check** | - | `node-metrics` now goes through the host gateway (`host.docker.internal:9100`, 57; #345), so `host-gateway` resolution is still a host question |

Notes:

- Profile-gated jobs now also include `vllm-embed`, the huihui bf16 and FP8 services
  (117-176), all with `profile_gated` and `service` labels.

---

## Original findings (history)

*Written before the fixes above; job lists, addresses and line numbers describe the code at
that time.*

**Result: FAIL** — 7 of 11 targets are DOWN. Every failure is the same root cause.

### Evidence

`GET http://localhost:9091/api/v1/targets` — 11 active targets, **4 up / 7 down**:

| Job | Scrape URL | Error |
| --- | --- | --- |
| comfyui | `http://10.10.10.2:8188/metrics` | no route to host |
| loadout-manager | `http://10.10.10.2:8800/health` | context deadline exceeded |
| ollama | `http://10.10.10.2:11434/metrics` | context deadline exceeded |
| open-webui | `http://10.10.10.2:3000/metrics` | context deadline exceeded |
| vllm-4gpu | `http://10.10.10.2:8002/metrics` | context deadline exceeded |
| vllm-pair-a | `http://10.10.10.2:8000/metrics` | context deadline exceeded |
| vllm-pair-b | `http://10.10.10.2:8001/metrics` | context deadline exceeded |

### Root cause

All seven point at `10.10.10.2`, which is not an address this host holds.
`hostname -I` reports:

```
169.254.3.1  192.168.1.103  192.168.1.102  172.21.0.1  172.22.0.1
172.20.0.1   172.17.0.1     172.18.0.1     172.19.0.1
```

The workstation is on **192.168.1.102 / 192.168.1.103**; the `10.10.10.0/24` network
from the Ph03+ specs does not exist here. `configs/prometheus/prometheus.yml`
hardcodes the old address, so these scrapes can never succeed.

The four targets that are UP are the ones scraped by container name or localhost
rather than by that literal IP.

Note that several of these services *are* running and reachable on the correct
address — vllm-pair-a answers on `localhost:8000` (`/v1/models` returns
`current-model`), Ollama on 11434, loadout-manager on 8800. This is purely an
addressing fault, not a service outage.

### Verdict

Fails. Blocked on #51 / #32 — replacing the hardcoded `10.10.10.2` with a
resolvable name fixes all seven at once.

### Resolution

Branch `fix/prometheus-scrape-targets` (not yet deployed to the workstation).

Root cause was broader than the stale IP: Prometheus runs in a container, so a
host LAN address is the wrong frame of reference regardless of which IP is used.
Targets are now addressed from inside the container:

| Job | New target | Why |
| --- | --- | --- |
| ollama | `ollama:11434` | shares `ai-workstation` network |
| vllm-pair-a | `vllm-pair-a:8000` | shares `ai-workstation`; container port 8000 |
| vllm-pair-b | `vllm-pair-b:8000` | container port is 8000 (host 8001 is publish-only) |
| vllm-4gpu | `vllm-4gpu:8000` | container port is 8000 (host 8002 is publish-only) |
| comfyui | `comfyui:8188` | shares `ai-workstation` |
| open-webui | `open-webui:8080` | container port is 8080 (host 3000 is publish-only) |
| loadout-manager | `host.docker.internal:8800` | only on `ai-loadout`; prometheus gains `extra_hosts: host.docker.internal:host-gateway` |

Address fix alone does not make every target UP. Expected after deploy:

- **UP (when container running):** vllm-pair-a. vllm-pair-b / vllm-4gpu are
  profile-gated and mutually exclusive on GPUs, so they are UP only while their
  loadout is active (DNS failure otherwise is expected).
- **Still DOWN, endpoint does not exist:**
  - loadout-manager: `/health` is JSON, and there is no Prometheus-format
    endpoint in `loadout-manager/` (`/api/metrics/*` are JSON, no
    `prometheus_client`). Needs an exporter endpoint added; deliberately not
    done here.
  - ollama: stock Ollama serves no `/metrics`. Needs a sidecar exporter.
  - comfyui: stock ComfyUI serves no `/metrics`. Needs a custom node/exporter.
  - open-webui: no Prometheus pull endpoint in stock config (OTLP push only).
  - These four were not removed so alerting intent is preserved, but they
    will keep tripping the `ServiceDown` (`up == 0`) alert until an exporter
    is added or the jobs are dropped. Follow-up decision needed.

Not verified from the dev machine: live reachability, `host-gateway` resolution
on the workstation, and the Ollama/ComfyUI/Open WebUI `/metrics` claims (based on
upstream behaviour, not probed on the live containers). Verify with
`curl -s localhost:9091/api/v1/targets` after `docker compose -f
docker/compose.monitoring.yml up -d prometheus` and a Prometheus config reload.
If UFW is later enabled (TASK-071), allow docker bridge to host port 8800 or the
loadout-manager scrape will time out.
### Alert rules

Follow-up audit of `configs/prometheus/alerts.yml` against what is actually
scraped. Several rules referenced metrics nothing in this estate emits, so they
could never fire. Checked statically (promtool, dcgm-exporter 3.3.6
`default-counters.csv`, vLLM 0.31 source); the live workstation was not reachable.

| Rule | Problem | Action |
| --- | --- | --- |
| `vLLMHighLatency` | `vllm_request_duration_seconds` does not exist; `histogram_quantile` was fed a raw series | Rewritten on `vllm:e2e_request_latency_seconds_bucket` with `rate()` and `sum by (le, ...)` |
| `OllamaQueueBuildup` | `ollama_queue_size`: stock Ollama exports no metrics | Disabled (commented, with what an exporter would need) |
| `TrainingCheckpointError` | `training_checkpoint_errors_total`: nothing in the repo emits it | Disabled at first, then removed: nothing can feed it |
| `PrometheusStorageHigh` | `mountpoint="/prometheus"` exists only inside the prometheus container | Disabled at first, then removed: `FilesystemCritical` covers the backing host filesystem |
| `NVLinkErrors` | wrong field name (`..._ERR_COUNT_TOTAL`); field also commented out in the default counters CSV | Name corrected; still needs a custom counters CSV to be exported |
| `GPUECCDoublebitError` | valid name, but commented out in the default counters CSV | Unchanged; documented as requiring a counters CSV (and ECC enabled on the card) |
| `CPUHighTemperature` | matched `chip=~".*coretemp.*"`; host is AMD (`k10temp`) and `chip` is a sysfs path | Selects by driver name through `node_hwmon_chip_names` |
| `HighScrapeFail` | `rate()` of `prometheus_sd_failed_configs`, a gauge that is always 0 with static configs | Now rate of rejected scraped samples; unreachable targets stay with `ServiceDown` |
| `GPUPressure` | `rate()` of a PCIe throughput sample is noise | Reduced to `DCGM_FI_DEV_GPU_UTIL > 95` |
| `FilesystemCritical` | excluded `/` despite being the root-filesystem alert | Exclusion removed |
| `GPUVRAMCritical` | annotation said MB; DCGM reports MiB | Annotation only |
| `GPUVRAMWarning` | `FB_FREE < 2048` fires permanently while a vLLM profile holds 0.84-0.92 of each card (FR-18) | Removed; `GPUVRAMCritical` (< 1 GiB) stays, saturation is `vLLMKVCacheHigh` |
| `GPUHighPowerDraw` | `> 225` W fires at the A5500's normal ~229 W full-load draw (230 W cap) (FR-17) | Removed; replaced by `GPUXidError`, temperature alerts stay |

Not changed: `ServiceDown` (`up == 0`) semantics; a comment now lists the jobs
expected to be down. `NetworkInterfaceDown`'s device regex is unverified (needs
`ip -br link` on the host, and node-exporter is not on the host network
namespace). Unit tests: `configs/prometheus/tests/alerts_test.yml`.

### Follow-up: no permanently-down targets (#28)

Branch `fix/prometheus-targets-noise`. Live check after the address fix showed
six `ServiceDown` alerts firing permanently: loadout-manager (DNS for
`host.docker.internal` failed in the prometheus container, and `/health` is
JSON anyway), ollama / comfyui / open-webui (no Prometheus endpoint), and
vllm-pair-a / vllm-pair-b (profile-gated, not running). Decision taken:

| Job | Now |
| --- | --- |
| loadout-manager | scraped at `loadout-manager:8800/metrics` (new Prometheus endpoint) |
| ollama, comfyui, open-webui | removed from `prometheus.yml`; cadvisor covers container liveness |
| vllm-pair-a / pair-b / 4gpu | labelled `profile_gated="true"`, `service=<container>` |

`ServiceDown` now ignores profile-gated targets. `ProfileServiceDown` fires
when loadout-manager's `loadout_service_expected{service=...}` says the active
profile should be running a gated service and its target has been down for
10 minutes. Expected after deploy: every always-on target UP, the gated job of
the active profile UP, the other gated jobs DOWN without alerting.
