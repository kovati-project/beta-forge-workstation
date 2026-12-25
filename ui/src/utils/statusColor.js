// One mapping from a service status to a colour, used by the dot, the status
// tag, the dashboard tiles and the top bar (#288). Before this there were three
// copies that disagreed: an unknown status was red on the dashboard and gray
// elsewhere, and "stopped" was red on the Tools page.
//
// Statuses come from /api/services (running, starting, stopping, degraded,
// restarting, paused, stopped, error) and the runtime API (not_deployed).

const COLOURS = {
  running: 'green',
  starting: 'amber',
  stopping: 'amber',
  restarting: 'amber',
  degraded: 'amber',
  paused: 'amber',
  error: 'red',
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

/** Why a service is degraded, from /api/services' status_detail (#246): the
 *  backend sets it when a functional probe turned "running" into "degraded"
 *  (whisper's failed model load, #403). null otherwise, also while a pending
 *  start/stop is laid over the status (the detail is about the old one). */
export function statusDetail(service) {
  if (service?.status !== 'degraded') return null;
  const detail = service.status_detail;
  return typeof detail === 'string' && detail.trim() ? detail.trim() : null;
}

/** "Not deployed" for not_deployed; "Unknown" when there is no status. */
export function statusLabel(status) {
  if (!status) return 'Unknown';
  const text = String(status).replace(/_/g, ' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}
