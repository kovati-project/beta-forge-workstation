import React, { createContext, useReducer, useCallback, useMemo, useRef } from 'react';
import { keepUnchanged } from '../utils/keepUnchanged';

// Create context
export const AppContext = createContext();

// Initial state
const initialState = {
  activeProfile: null,       // string | null
  switching: false,          // bool — drives 1s polling mode
  phase: null,               // string | null — /status phase: step of the switch/stop in progress
  lastSwitched: null,        // epoch float
  runningServices: [],       // string[]
  lastError: null,           // string | null — /status last_error (failed switch/stop)
  gpus: [],                  // GPU status array from /status
  gpuTelemetry: null,        // { available, error } from /status; null until first poll
  switchTarget: null,        // { name, since, confirmed } for a switch this UI started
  services: {},              // { [name]: { status, port, gpus, uptime, cpu, mem } }
  servicesLoaded: false,     // bool — GET /api/services has answered at least once
  servicesError: null,       // string | null — why the last GET /api/services failed (cleared by the next good poll)
  serverServices: null,      // the last GET /api/services answer, before pendingServices is laid over it
  pendingServices: {},       // { [name]: 'starting' | 'stopping' } — a start/stop this UI has in flight
  statusError: null,         // string | null — why the last GET /status failed (cleared by the next good poll)
  alertCount: 0,             // int — drives Monitor badge
  alerts: null,              // { active: [...], available } — firing alerts from /api/alerts; null until the first poll
  systemMode: 'workstation', // 'workstation' | 'appliance'
};

// How long an activation this UI just started counts as "switching" before
// /status has confirmed it. Covers a poll that was already in flight when the
// POST went out and still reports switching: false.
export const SWITCH_CONFIRM_GRACE_MS = 10000;

// The services list as shown: the server's answer with the status of each
// start/stop still in flight laid over it, so a poll that answers before the
// action finishes cannot flip "starting" back to "stopped" (#287).
function overlayPending(services, pending) {
  if (!services) return services;
  const names = Object.keys(pending).filter((n) => services[n]);
  if (names.length === 0) return services;
  const out = { ...services };
  for (const n of names) out[n] = { ...services[n], status: pending[n] };
  return out;
}

// Reducer
export function appReducer(state, action) {
  switch (action.type) {
    case 'SET_GPU_STATUS': {
      // /status sends snake_case; map it to the camelCase state shape here.
      // A field that is absent (undefined) keeps the previous value, but an
      // explicit null from the backend (e.g. no active profile) is authoritative.
      const p = action.payload || {};
      const now = action.now ?? Date.now();
      const pick = (snake, camel) => (p[snake] !== undefined ? p[snake] : p[camel]);
      const activeProfile = pick('active_profile', 'activeProfile');
      const lastSwitched = pick('last_switched', 'lastSwitched');
      const runningServices = pick('running_services', 'runningServices');
      const gpuTelemetry = pick('gpu_telemetry', 'gpuTelemetry');
      const lastError = pick('last_error', 'lastError');
      const phase = p.phase;
      const serverSwitching = p.switching !== undefined ? Boolean(p.switching) : state.switching;

      // Track a switch this UI started: once /status reports it, it is
      // confirmed; once a confirmed switch ends, the target is cleared. Until
      // confirmed (and within the grace period) keep showing it as switching.
      let switchTarget = state.switchTarget;
      if (switchTarget) {
        if (serverSwitching) {
          switchTarget = switchTarget.confirmed ? switchTarget : { ...switchTarget, confirmed: true };
        } else if (switchTarget.confirmed || now - switchTarget.since > SWITCH_CONFIRM_GRACE_MS) {
          switchTarget = null;
        }
      }
      const switching = serverSwitching || Boolean(switchTarget && !switchTarget.confirmed);

      return keepUnchanged(state, {
        ...state,
        statusError: null,
        activeProfile: activeProfile !== undefined ? activeProfile : state.activeProfile,
        switching,
        phase: phase !== undefined ? phase : state.phase,
        switchTarget,
        lastSwitched: lastSwitched !== undefined ? lastSwitched : state.lastSwitched,
        lastError: lastError !== undefined ? lastError : state.lastError,
        gpus: Array.isArray(p.gpus) ? p.gpus : state.gpus,
        gpuTelemetry: gpuTelemetry !== undefined ? gpuTelemetry : state.gpuTelemetry,
        runningServices: Array.isArray(runningServices) ? runningServices : state.runningServices,
      });
    }
    case 'SWITCH_STARTED': {
      // POST /activate was accepted; the backend has already raised its
      // switching flag, so show it now instead of on the next poll.
      return {
        ...state,
        switching: true,
        switchTarget: {
          name: action.payload,
          since: action.now ?? Date.now(),
          confirmed: false,
        },
      };
    }
    case 'SET_SERVICES': {
      const { services } = action.payload;
      if (!services) return state;
      return keepUnchanged(state, {
        ...state,
        serverServices: services,
        services: overlayPending(services, state.pendingServices),
        servicesLoaded: true,
        servicesError: null,
      });
    }
    // A start/stop this UI sent: show `status` ('starting' / 'stopping') until it ends.
    case 'SERVICE_ACTION_STARTED': {
      const { name, status } = action.payload;
      const pendingServices = { ...state.pendingServices, [name]: status };
      return {
        ...state,
        pendingServices,
        services: overlayPending(state.serverServices || state.services, pendingServices),
      };
    }
    // ... and when it has ended (either way), show what the server last said.
    case 'SERVICE_ACTION_ENDED': {
      if (!(action.payload in state.pendingServices)) return state;
      const pendingServices = { ...state.pendingServices };
      delete pendingServices[action.payload];
      return {
        ...state,
        pendingServices,
        services: overlayPending(state.serverServices || state.services, pendingServices),
      };
    }
    // A failed poll keeps the last list (if any) and records why; the next good poll clears it.
    case 'SET_SERVICES_ERROR': {
      return state.servicesError === action.payload ? state : { ...state, servicesError: action.payload };
    }
    case 'SET_STATUS_ERROR': {
      return state.statusError === action.payload ? state : { ...state, statusError: action.payload };
    }
    case 'SET_ALERT_COUNT': {
      if (state.alertCount === action.payload) return state;
      return {
        ...state,
        alertCount: action.payload,
      };
    }
    case 'SET_ALERTS': {
      return keepUnchanged(state, {
        ...state,
        alerts: action.payload,
      });
    }
    case 'SET_SYSTEM_MODE': {
      // Dispatched on every /status poll: keep the same state when nothing changed.
      if (state.systemMode === action.payload) return state;
      return {
        ...state,
        systemMode: action.payload,
      };
    }
    case 'SET_LAST_SWITCHED': {
      return {
        ...state,
        lastSwitched: action.payload,
      };
    }
    default:
      return state;
  }
}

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

  const setStatusError = useCallback((message) => {
    dispatch({ type: 'SET_STATUS_ERROR', payload: message });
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

  const setLastSwitched = useCallback((timestamp) => {
    dispatch({ type: 'SET_LAST_SWITCHED', payload: timestamp });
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
    setLastSwitched,
    startSwitch,
    serviceActionStarted,
    serviceActionEnded,
    registerServicesRefresh,
    refreshServices,
  }), [
    state, setGpuStatus, setServices, setServicesError, setStatusError, setAlertCount,
    setAlerts, setSystemMode, setLastSwitched, startSwitch, serviceActionStarted, serviceActionEnded,
    registerServicesRefresh, refreshServices,
  ]);

  return (
    <AppContext.Provider value={value}>
      {children}
    </AppContext.Provider>
  );
}

// Custom hook for consuming context
export function useApp() {
  const context = React.useContext(AppContext);
  if (!context) {
    throw new Error('useApp must be used within AppProvider');
  }
  return context;
}
