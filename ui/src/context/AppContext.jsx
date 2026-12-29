import { useReducer, useCallback, useMemo, useRef } from 'react';
import { AppContext } from './appContextObject';
import { appReducer, initialState } from './appReducer';

// The provider for the app-wide state. The context object, the reducer and
// useApp live in appContextObject.js, appReducer.js and useApp.js, so this
// file exports only a component and Fast Refresh keeps working (#288).

// Provider component
export function AppProvider({ children }) {
  const [state, dispatch] = useReducer(appReducer, initialState);

  const setGpuStatus = useCallback((data) => {
    dispatch({ type: 'SET_GPU_STATUS', payload: data });
  }, []);

  const setServices = useCallback((data) => {
    dispatch({ type: 'SET_SERVICES', payload: data });
  }, []);

  const setServicesError = useCallback((message) => {
    dispatch({ type: 'SET_SERVICES_ERROR', payload: message });
  }, []);

  // `shown`: what the sidebar says for it (useGpuStatus).
  const setStatusError = useCallback((message, shown = null) => {
    dispatch({ type: 'SET_STATUS_ERROR', payload: message, shown });
  }, []);

  const setAlertCount = useCallback((count) => {
    dispatch({ type: 'SET_ALERT_COUNT', payload: count });
  }, []);

  const setAlerts = useCallback((alerts) => {
    dispatch({ type: 'SET_ALERTS', payload: alerts });
  }, []);

  const setSystemMode = useCallback((mode) => {
    dispatch({ type: 'SET_SYSTEM_MODE', payload: mode });
  }, []);

  const setActivity = useCallback((activity) => {
    dispatch({ type: 'SET_ACTIVITY', payload: activity });
  }, []);

  // `reason`: the text the feed shows for it (useActivity).
  const activityFailed = useCallback((reason) => {
    dispatch({ type: 'ACTIVITY_FAILED', payload: reason });
  }, []);

  const startSwitch = useCallback((profileName) => {
    dispatch({ type: 'SWITCH_STARTED', payload: profileName });
  }, []);

  const serviceActionStarted = useCallback((name, status) => {
    dispatch({ type: 'SERVICE_ACTION_STARTED', payload: { name, status } });
  }, []);

  const serviceActionEnded = useCallback((name) => {
    dispatch({ type: 'SERVICE_ACTION_ENDED', payload: name });
  }, []);

  // The /api/services poll (useServices, mounted once by Shell) registers its
  // refresh here, so a page that needs the list now (after a start/stop, or a
  // Refresh) asks that poll instead of fetching the list again (#287).
  // refreshServices() resolves once a poll started after the call has ended.
  const servicesRefresh = useRef(null);
  const registerServicesRefresh = useCallback((refresh) => {
    servicesRefresh.current = refresh;
    return () => {
      if (servicesRefresh.current === refresh) servicesRefresh.current = null;
    };
  }, []);
  const refreshServices = useCallback(
    () => (servicesRefresh.current ? servicesRefresh.current() : Promise.resolve()),
    [],
  );

  // Memoized: a new object every render would re-render every consumer even
  // when the state did not change (#287).
  const value = useMemo(() => ({
    state,
    dispatch,
    setGpuStatus,
    setServices,
    setServicesError,
    setStatusError,
    setAlertCount,
    setAlerts,
    setSystemMode,
    setActivity,
    activityFailed,
    startSwitch,
    serviceActionStarted,
    serviceActionEnded,
    registerServicesRefresh,
    refreshServices,
  }), [
    state, setGpuStatus, setServices, setServicesError, setStatusError, setAlertCount,
    setAlerts, setSystemMode, setActivity, activityFailed, startSwitch, serviceActionStarted, serviceActionEnded,
    registerServicesRefresh, refreshServices,
  ]);

  return (
    <AppContext.Provider value={value}>
      {children}
    </AppContext.Provider>
  );
}
