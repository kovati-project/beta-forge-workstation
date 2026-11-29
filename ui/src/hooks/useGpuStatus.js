import { useEffect, useRef } from 'react';
import { useApp } from '../context/AppContext';
import { errorDetail } from '../utils/apiErrors';

export function useGpuStatus() {
  const { state, setGpuStatus, setLastSwitched, setStatusError } = useApp();
  const intervalRef = useRef(null);

  useEffect(() => {
    const pollGpuStatus = async () => {
      try {
        const response = await fetch('/status');
        if (response.ok) {
          const data = await response.json();
          setGpuStatus(data);
        } else {
          setStatusError(await errorDetail(response, `GET /status answered HTTP ${response.status}`));
        }
      } catch (error) {
        console.error('Failed to fetch GPU status:', error);
        setStatusError(error.message || 'GET /status failed');
      }
    };

    // Initial poll
    pollGpuStatus();

    // Set up polling: 1s when switching, 3s otherwise
    const interval = state.switching ? 1000 : 3000;
    intervalRef.current = setInterval(pollGpuStatus, interval);

    return () => {
      if (intervalRef.current) {
        clearInterval(intervalRef.current);
      }
    };
  }, [state.switching, setGpuStatus, setLastSwitched, setStatusError]);
}
