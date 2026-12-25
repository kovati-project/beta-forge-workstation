# Runbook: change dcgm-exporter's counters CSV

**File:** `configs/dcgm/counters.csv` (mounted read-only into `dcgm-exporter` at `/etc/dcgm-exporter/counters.csv`, selected with `DCGM_EXPORTER_COLLECTORS`)  
**Tracks:** issue #219 (`DCGM_FI_DEV_THERMAL_VIOLATION` + the `GPUThermalThrottling` alert), issue #290 (`DCGM_FI_DEV_ECC_DBE_VOL_TOTAL` + `GPUECCDoublebitError`, `DCGM_FI_DEV_NVLINK_CRC_FLIT_ERROR_COUNT_TOTAL` + `NVLinkErrors`)  
**Applies to:** the workstation host (`adapress`)

## Read first

`counters.csv` is a copy of the pinned image's `/etc/dcgm-exporter/default-counters.csv`
(`nvcr.io/nvidia/k8s/dcgm-exporter:3.3.6-3.4.2-ubuntu22.04`) with three lines
uncommented: `DCGM_FI_DEV_THERMAL_VIOLATION` (#219), `DCGM_FI_DEV_ECC_DBE_VOL_TOTAL` and
`DCGM_FI_DEV_NVLINK_CRC_FLIT_ERROR_COUNT_TOTAL` (#290). **A malformed CSV, or a field
the GPU does not support, makes dcgm-exporter fail to start, which stops ALL GPU
metrics** (dashboards, `GPUPressure` and every other GPU alert). Always validate on
a throwaway container before recreating the real exporter.

When the image tag is bumped, regenerate the CSV from the new image's default and
re-apply the change:

```bash
docker run --rm --entrypoint cat <new-image> /etc/dcgm-exporter/default-counters.csv > /tmp/default.csv
diff /tmp/default.csv configs/dcgm/counters.csv   # only the three lines above may differ
```

## Validate on the host (before touching the live exporter)

1. Record the rollback state: the running image tag
   (`docker inspect dcgm-exporter --format '{{.Config.Image}}'`) and keep a copy of
   the previous CSV, or note that the previous state is "image default, no mount"
   (`git show main:docker/compose.monitoring.yml`).
2. Start a throwaway exporter on a spare port (9401) with the same image and the
   new CSV, alongside the live one:

   ```bash
   docker run -d --rm --name dcgm-exporter-test --gpus all --cap-add SYS_ADMIN \
     -p 127.0.0.1:9401:9400 \
     -e DCGM_EXPORTER_KUBERNETES=false \
     -e DCGM_EXPORTER_COLLECTORS=/etc/dcgm-exporter/counters.csv \
     -v "$PWD/configs/dcgm/counters.csv:/etc/dcgm-exporter/counters.csv:ro" \
     nvcr.io/nvidia/k8s/dcgm-exporter:3.3.6-3.4.2-ubuntu22.04
   # The first metrics take about 45 s (30 s collect interval): wait up to 90 s for 4 GPUs.
   for _ in $(seq 18); do
     [ "$(curl -s localhost:9401/metrics | grep -c '^DCGM_FI_DEV_GPU_TEMP')" = 4 ] && break
     sleep 5
   done
   docker ps --filter name=dcgm-exporter-test   # must still be running
   docker logs dcgm-exporter-test 2>&1 | tail -20         # no "error"/"fatal"
   ```

3. Confirm the counter exists for the RTX A5500s (one series per GPU):

   ```bash
   curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_THERMAL_VIOLATION'
   curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_NVLINK_CRC_FLIT_ERROR_COUNT_TOTAL'
   curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_ECC_DBE_VOL_TOTAL'
   curl -s localhost:9401/metrics | grep -c '^DCGM_FI_DEV_GPU_TEMP'   # same GPU count
   ```

   If `THERMAL_VIOLATION` has no series, or the container exited, **stop**: do not
   deploy. If the container exits or logs an error naming `ECC_DBE_VOL_TOTAL` or
   `NVLINK_CRC_FLIT_ERROR_COUNT_TOTAL`, comment that one line out again (each can be
   dropped on its own) and repeat. Check ECC with `nvidia-smi -q -d ECC`: while it is
   disabled on a card, `ECC_DBE_VOL_TOTAL` may have no series for it and
   `GPUECCDoublebitError` cannot fire (`nvidia-smi -e 1` and a reboot enable it). Remove the line or fix the CSV and repeat.
4. Remove the test container: `docker rm -f dcgm-exporter-test`.

## Deploy

```bash
docker compose -f docker/compose.monitoring.yml up -d dcgm-exporter prometheus
curl -s localhost:9400/metrics | grep -c '^DCGM_FI_DEV_THERMAL_VIOLATION'
```

`scripts/update.sh` does this after a pull that changes these files: it restarts
`dcgm-exporter` and sends Prometheus a SIGHUP. By hand, `up -d` does not notice a
changed file: `docker restart dcgm-exporter` and `docker kill -s HUP prometheus`.
Prometheus must be reloaded so it loads the enabled `GPUThermalThrottling`
rule; check `http://localhost:9091/rules`. Confirm the other GPU metrics
(`DCGM_FI_DEV_GPU_TEMP`, ...) are still flowing and the dcgm-exporter target is up.

## Profiling fields (`DCGM_FI_PROF_*`)

The CSV exports none, so the dashboard has no "Tensor Core Utilization" panel (#402:
the panel queried `DCGM_FI_PROF_PIPE_TENSOR_ACTIVE`, which was never exported).
Whether the A5500's profiling module provides it has not been checked. To try, add
`DCGM_FI_PROF_PIPE_TENSOR_ACTIVE, gauge, Ratio of cycles the tensor pipes are active.`
to the CSV, validate it on the throwaway exporter as above, confirm that `/metrics`
has one series per GPU, and only then restore the panel from git history.

## Roll back

Revert the compose change (drop the `DCGM_EXPORTER_COLLECTORS` env and the CSV
mount) and `docker compose ... up -d dcgm-exporter`, with the previous image tag
if it was bumped. The `GPUThermalThrottling` rule then has no series and stays
silent; revert it too if you want it gone.
