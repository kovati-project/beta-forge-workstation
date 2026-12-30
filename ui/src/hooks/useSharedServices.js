import { useCallback, useEffect, useRef, useState } from 'react';
import { useApp } from '../context/useApp';
import { asSentence } from '../utils/apiErrors';

// The service list as the app's /api/services poll last saw it, for a panel
// that shows the status of some services (Expose). Reading it from the app
// state instead of fetching /api/services again means one request every 10 s
// however many panels show it (#287).
//
// - `loading`: no answer yet (and no error).
// - `error`: the list could never be read (show "unavailable" instead of it).
// - `staleReason`: the last poll failed but an older list is shown.
// - `refresh()`: poll now; resolves once that answer is in the state.
export function useSharedServices() {
  const { state, refreshServices } = useApp();
  const [refreshing, setRefreshing] = useState(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      await refreshServices();
    } finally {
      if (mounted.current) setRefreshing(false);
    }
  }, [refreshServices]);

  const { services, servicesLoaded, servicesError } = state;
  return {
    services: services || {},
    loading: !servicesLoaded && !servicesError,
    error: servicesLoaded ? null : servicesError,
    staleReason: servicesLoaded && servicesError
      ? `${asSentence(servicesError)} Showing the last list received.`
      : null,
    refresh,
    refreshing,
  };
}
