import { useEffect, useRef } from 'react';
import { useApp } from '../context/useApp';
import { NO_FOLLOW, failureLine, isSignedOut, readFailure } from '../utils/apiErrors';
import { usePoll } from './usePoll';

export const STATUS_POLL_MS = 3000;
export const STATUS_POLL_SWITCHING_MS = 1000;
const UNREACHABLE = 'Backend unreachable';

// Polls /status: every 1 s while a switch is in progress, 3 s otherwise. One
// request at a time (the next is scheduled when the last one ends), so a slow
// /status never stacks requests and an old answer cannot land after a newer
// one and flip `switching` back (#287). Paused while the tab is hidden.
// A failure is recorded with what the sidebar shows for it (utils/apiErrors.js
// readFailure, failureLine): no answer, signed out, or the server's reason.
export function useGpuStatus() {
  const { state, setGpuStatus, setStatusError, setSystemMode } = useApp();
  const switching = state.switching;

  const refresh = usePoll(async ({ active, signal }) => {
    try {
      const response = await fetch('/status', { ...NO_FOLLOW, signal });
      if (!active()) return;
      if (response.ok && !isSignedOut(response)) {
        const data = await response.json();
        if (!active()) return;
        setGpuStatus(data);
        // KOVATI_OS_MODE as the backend applies it (#284). An older backend
        // does not send it: keep the current mode then.
        if (data?.system_mode === 'appliance' || data?.system_mode === 'workstation') {
          setSystemMode(data.system_mode);
        }
      } else {
        const failure = await readFailure(response);
        const detail = failure.reason || (response.type === 'opaqueredirect'
          ? 'GET /status was redirected to the sign-in page'
          : `GET /status answered HTTP ${response.status}`);
        if (active()) setStatusError(detail, failureLine(failure, UNREACHABLE, 'Backend error: '));
      }
    } catch (error) {
      if (!active()) return;
      console.error('Failed to fetch GPU status:', error);
      // a 200 whose body is not JSON is an answer, not "unreachable"
      const shown = failureLine(await readFailure(error), UNREACHABLE);
      if (active()) setStatusError(error.message || 'GET /status failed', shown);
    }
  }, switching ? STATUS_POLL_SWITCHING_MS : STATUS_POLL_MS);

  // A switch just started: look now rather than at the end of the 3 s wait.
  const wasSwitching = useRef(switching);
  useEffect(() => {
    if (switching && !wasSwitching.current) refresh();
    wasSwitching.current = switching;
  }, [switching, refresh]);
}
