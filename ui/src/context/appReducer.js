// The app-wide state and its reducer (#288: kept apart from AppProvider so
// AppContext.jsx exports only a component and Fast Refresh keeps working).
import { keepUnchanged } from '../utils/keepUnchanged';
import { mergeGpuIndices } from '../utils/gpus';

// Initial state
export const initialState = {
  activeProfile: null,       // string | null
  switching: false,          // bool — drives 1s polling mode
  phase: null,               // string | null — /status phase: step of the switch/stop in progress
  lastSwitched: null,        // epoch float
  runningServices: [],       // string[]
  settledServices: null,     // runningServices as /status last had them with no switch under way; null until then
  skippedServices: [],       // [{service, reason}] the active loadout was started without
  health: null,              // {state, services} | null — /status health: the active loadout's start
  lastError: null,           // string | null — /status last_error (failed switch/stop)
  lastErrorAt: null,         // epoch float — /status last_error_at: tells one failure from the next
  shownErrorAt: undefined,   // the lastErrorAt that is not news; undefined until /status first answers
  gpus: [],                  // GPU status array from /status
  knownGpus: [],             // indices of every GPU /status has listed since the page was loaded
  gpuBridges: {},            // { [index]: nvlink_bridge } as each of those GPUs was last listed
  gpuTelemetry: null,        // { available, error, unreadable: [{index, error, nvlink_bridge}] } from /status; null until first poll
  switchTarget: null,        // { name, since, confirmed } for a switch this UI started
  services: {},              // { [name]: { status, port, gpus, uptime, cpu, mem } }
  servicesLoaded: false,     // bool — GET /api/services has answered at least once
  servicesError: null,       // string | null — why the last GET /api/services failed (cleared by the next good poll)
  serverServices: null,      // the last GET /api/services answer, before pendingServices is laid over it
  pendingServices: {},       // { [name]: 'starting' | 'stopping' } — a start/stop this UI has in flight
  statusError: null,         // string | null — why the last GET /status failed (cleared by the next good poll)
  statusShown: null,         // string | null — what the sidebar says for that failure (utils/apiErrors.js failureText)
  envWritePending: null,     // {message, copies, command} | null — /status: an unfinished docker/.env write
  stateNotRead: null,        // string | null — /status: why the saved state is not (all) shown
  stateNotSaved: null,       // string | null — /status: why the running loadout could not be saved
  alertCount: 0,             // int — drives Monitor badge
  alerts: null,              // { active: [...], available } — firing alerts from /api/alerts; null until the first poll
  systemMode: 'workstation', // 'workstation' | 'appliance'
  activity: null,            // the last good GET /api/activity answer; null until the first
  activityFailed: false,     // false, or why the latest GET /api/activity failed (the text the feed shows)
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
      const skippedServices = pick('skipped_services', 'skippedServices');
      const gpuTelemetry = pick('gpu_telemetry', 'gpuTelemetry');
      const health = p.health;
      const lastError = pick('last_error', 'lastError');
      const lastErrorAt = pick('last_error_at', 'lastErrorAt');
      const envWritePending = pick('env_write_pending', 'envWritePending');
      const stateNotRead = pick('state_not_read', 'stateNotRead');
      const stateNotSaved = pick('state_not_saved', 'stateNotSaved');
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
        statusShown: null,
        activeProfile: activeProfile !== undefined ? activeProfile : state.activeProfile,
        switching,
        phase: phase !== undefined ? phase : state.phase,
        switchTarget,
        lastSwitched: lastSwitched !== undefined ? lastSwitched : state.lastSwitched,
        lastError: lastError !== undefined ? lastError : state.lastError,
        lastErrorAt: lastErrorAt !== undefined ? lastErrorAt : state.lastErrorAt,
        // A failure the first answer carries was there when the app was opened.
        shownErrorAt: state.shownErrorAt !== undefined ? state.shownErrorAt : lastErrorAt ?? null,
        envWritePending: envWritePending !== undefined ? envWritePending : state.envWritePending,
        stateNotRead: stateNotRead !== undefined ? stateNotRead : state.stateNotRead,
        stateNotSaved: stateNotSaved !== undefined ? stateNotSaved : state.stateNotSaved,
        gpus: Array.isArray(p.gpus) ? p.gpus : state.gpus,
        // Only ever grows: a GPU that drops out of `gpus` is then shown as missing.
        knownGpus: Array.isArray(p.gpus)
          ? mergeGpuIndices(state.knownGpus, [...p.gpus, ...(gpuTelemetry?.unreadable || [])].map((g) => g.index))
          : state.knownGpus,
        gpuBridges: Array.isArray(p.gpus)
          ? { ...state.gpuBridges, ...Object.fromEntries([...p.gpus, ...(gpuTelemetry?.unreadable || [])].map((g) => [g.index, g.nvlink_bridge ?? null])) }
          : state.gpuBridges,
        gpuTelemetry: gpuTelemetry !== undefined ? gpuTelemetry : state.gpuTelemetry,
        runningServices: Array.isArray(runningServices) ? runningServices : state.runningServices,
        // A switch empties the list and then fills it again: not news until it has ended.
        settledServices: !switching && Array.isArray(runningServices) ? runningServices : state.settledServices,
        skippedServices: Array.isArray(skippedServices) ? skippedServices : state.skippedServices,
        health: health !== undefined ? health : state.health,
      });
    }
    // LoadoutError has announced this failure.
    case 'ERROR_SHOWN': {
      return state.shownErrorAt === action.payload ? state : { ...state, shownErrorAt: action.payload };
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
      const shown = action.shown ?? null;
      if (state.statusError === action.payload && state.statusShown === shown) return state;
      return { ...state, statusError: action.payload, statusShown: shown };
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
    case 'SET_ACTIVITY': {
      return keepUnchanged(state, {
        ...state,
        activity: action.payload,
        activityFailed: false,
      });
    }
    case 'ACTIVITY_FAILED': {
      return keepUnchanged(state, { ...state, activityFailed: action.payload || true });
    }
    case 'SET_SYSTEM_MODE': {
      // Dispatched on every /status poll: keep the same state when nothing changed.
      if (state.systemMode === action.payload) return state;
      return {
        ...state,
        systemMode: action.payload,
      };
    }
    default:
      return state;
  }
}
