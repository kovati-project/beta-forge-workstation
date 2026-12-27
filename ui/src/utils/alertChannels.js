// How the alert channels (GET /api/alerts/channels) are described in the UI.
// The API returns settings only; nothing here can show a secret.
import { localTime } from './localTime.js';

export const CHANNEL_LABELS = { webhook: 'Webhook', email: 'Email' };

export const SEVERITY_LABELS = { info: 'info and up', warning: 'warning and up', critical: 'critical only' };

// { kind: 'on' | 'off' | 'error', summary } for one channel state.
//   on     configured; summary is what it sends to
//   error  configured but unusable (the API's `error`, which never holds a secret)
//   off    not configured
export function describeChannel(state) {
  if (!state || typeof state !== 'object') return { kind: 'off', summary: 'Not configured' };
  if (state.error) return { kind: 'error', summary: state.error };
  if (!state.enabled) return { kind: 'off', summary: 'Not configured' };

  if (state.host && state.scheme) {
    const auth = state.auth && state.auth !== 'none' ? `, ${state.auth} auth` : '';
    return { kind: 'on', summary: `${state.scheme}://${state.host}, ${state.format || 'json'} payload${auth}` };
  }
  if (state.smtp_host) {
    const n = Number.isInteger(state.recipients) ? state.recipients : 0;
    const login = state.auth ? ', with login' : '';
    return {
      kind: 'on',
      summary: `${n} recipient${n === 1 ? '' : 's'} via ${state.smtp_host}:${state.port} (${state.security}${login})`,
    };
  }
  return { kind: 'on', summary: 'Configured' };
}

// One line for the last delivery attempt, or null when none was made since the
// loadout-manager started (the result is held in memory).
export function describeLastResult(result) {
  if (!result || typeof result !== 'object') return null;
  const when = ` at ${localTime(result.at)}`;
  return result.ok
    ? { ok: true, text: `Last delivery succeeded${when}` }
    : { ok: false, text: `Last delivery failed${when}${result.error ? `: ${result.error}` : ''}` };
}

// A channel can be tested when it is configured, or half-configured (the test then
// reports the configuration error).
export function canTest(channels) {
  return Object.values(channels || {}).some((s) => s && (s.enabled || s.error));
}
