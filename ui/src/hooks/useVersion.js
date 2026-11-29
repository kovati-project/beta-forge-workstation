import { useEffect, useState } from 'react';

// Release version of the running loadout-manager (GET /api/version). Fetched
// once: it only changes when the backend is redeployed. null until known, and
// null when the API is unreachable or does not report one.
export function useVersion() {
  const [info, setInfo] = useState(null);

  useEffect(() => {
    let cancelled = false;
    fetch('/api/version')
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => { if (!cancelled && data) setInfo(data); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, []);

  const version = info?.version && info.version !== 'unknown' ? info.version : null;
  return { version, info };
}
