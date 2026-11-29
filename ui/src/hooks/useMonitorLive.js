import { useEffect, useState } from 'react';
import { getContainerMetrics, getGPUMetrics, getSystemMetrics } from '../utils/monitorAPI';

const GPU_POLL_MS = 5000;
const HOST_POLL_MS = 15000;

// Live values for the Monitor overview (NVML via /api/metrics/gpu, psutil via
// /api/metrics/system, cAdvisor via /api/metrics/containers). These do not depend
// on Prometheus, so they keep working when the history graphs are unavailable.
// Each value is null until its first answer; the API helpers return {} / [] when a
// request fails, which the panels show as "unavailable".
export function useMonitorLive() {
  const [gpu, setGpu] = useState(null);
  const [system, setSystem] = useState(null);
  const [containers, setContainers] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const loadGpu = async () => {
      const data = await getGPUMetrics();
      if (!cancelled) setGpu(data);
    };
    loadGpu();
    const id = setInterval(loadGpu, GPU_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    const loadHost = async () => {
      const [sys, cont] = await Promise.all([getSystemMetrics(), getContainerMetrics()]);
      if (cancelled) return;
      setSystem(sys);
      setContainers(cont);
    };
    loadHost();
    const id = setInterval(loadHost, HOST_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, []);

  return { gpu, system, containers };
}
