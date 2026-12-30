// One mapping from a service status to a colour, used by the dot, the status
// tag, the dashboard tiles and the top bar (#288). Before this there were three
// copies that disagreed: an unknown status was red on the dashboard and gray
// elsewhere, and "stopped" was red on the Tools page.
//
// Statuses come from /api/services (running, starting, stopping, degraded,
// restarting, crash_loop, paused, stopped, error) and the runtime API
// (not_deployed).

const COLOURS = {
  running: 'green',
  starting: 'amber',
  stopping: 'amber',
  restarting: 'amber',
  degraded: 'amber',
  paused: 'amber',
  error: 'red',
  crash_loop: 'red',
  dead: 'red',
  unhealthy: 'red',
  stopped: 'gray',
  exited: 'gray',
  created: 'gray',
  not_deployed: 'gray',
};

// Colour names a DotStatus/Tag variant accepts directly.
export const COLOUR_NAMES = ['green', 'amber', 'red', 'gray', 'cyan', 'purple'];

/** 'green' | 'amber' | 'red' | 'gray' for a status; anything unknown is gray. */
export function statusColor(status) {
  return Object.prototype.hasOwnProperty.call(COLOURS, status) ? COLOURS[status] : 'gray';
}

/** True for statuses that mean something is wrong (counted as errors, not idle). */
export function isErrorStatus(status) {
  return statusColor(status) === 'red';
}

// Statuses of a container Docker keeps up: its switch is on and stops it. A
// start would do nothing to a restarting one.
const SWITCHED_ON = new Set(['running', 'restarting', 'crash_loop']);

export function isSwitchedOn(status) {
  return SWITCHED_ON.has(status);
}

// stopped, error: a training job that has ended, and how; other services have no detail then.
const WITH_DETAIL = new Set(['degraded', 'crash_loop', 'stopped', 'error']);

/** Why a service is degraded or in a crash loop, from /api/services'
 *  status_detail: a functional probe turned "running" into "degraded" (#246,
 *  whisper's failed model load, #403), or Docker keeps restarting it. null
 *  otherwise, also while a pending start/stop is laid over the status (the
 *  detail is about the old one). */
export function statusDetail(service) {
  if (!WITH_DETAIL.has(service?.status)) return null;
  const detail = service.status_detail;
  return typeof detail === 'string' && detail.trim() ? detail.trim() : null;
}

/** "Not deployed" for not_deployed; "Unknown" when there is no status. */
export function statusLabel(status) {
  if (!status) return 'Unknown';
  const text = String(status).replace(/_/g, ' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}
