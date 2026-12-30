// Monitor API utilities
import {
  NO_FOLLOW, apiError, errorDetail, failureLine, failureText, isSignedOut, readFailure, unavailableFrom,
} from './apiErrors.js';
import { DOCKER_READ_TIMEOUT_MS, withReadLimit } from './readLimit.js';
import { SAVE_TIMEOUT_MS, withSaveLimit } from './saveLimit.js';

// A request given up on says so ("no answer within 30 seconds"); any other failure to
// get an answer is `text`.
const timeoutOr = (error, text) => (error?.name === 'TimeoutError' ? error.message : text);

// `signal` in the polled helpers below is the poll's (utils/poll.js). An AbortError
// is the poller going away, not a failure to log; a timeout is one.
// A failed read is {failed: <text to show>} (failureText).
//
// The reads below that have their own words for an answer without a reason use
// failedText: `unreachable` for no answer, the sign-in texts, NOT_JSON, or the
// server's reason, else `noReason`.
const failedText = (failure, unreachable, noReason) => (
  failure.kind === 'answered' ? failure.reason || noReason : failureLine(failure, unreachable)
);

export async function getGPUMetrics({ signal } = {}) {
  const unreachable = 'Could not reach /api/metrics/gpu';
  try {
    const response = await fetch('/api/metrics/gpu', { ...NO_FOLLOW, signal });
    if (response.ok && !isSignedOut(response)) return await response.json();
    return { failed: await failureText(response, unreachable) };
  } catch (error) {
    if (error?.name !== 'AbortError') console.error('Failed to fetch GPU metrics:', error);
    return { failed: await failureText(error, unreachable) };
  }
}

export async function getSystemMetrics() {
  try {
    const response = await fetch('/api/metrics/system');
    if (response.ok) return await response.json();
    return {};
  } catch (error) {
    console.error('Failed to fetch system metrics:', error);
    return {};
  }
}

// {available: true, containers: [...]}, or {available: false, reason} when the
// request failed or the API could not query Prometheus (503, #289). A container's cpu_percent,
// restarts and oom_killed are null when their source did not answer. An expired
// sign-in is SIGNED_OUT, and no answer (also Caddy's empty 502/504) is "Could not
// reach" (failureText).
export async function getContainerMetrics({ signal } = {}) {
  const unreachable = 'Could not reach /api/metrics/containers';
  try {
    const response = await fetch('/api/metrics/containers', { ...NO_FOLLOW, signal });
    if (response.ok && !isSignedOut(response)) return await response.json();
    const down = await unavailableFrom(response);
    if (down) return down;
    const failure = await readFailure(response);
    return { available: false, reason: failedText(failure, unreachable, `Container metrics request failed (HTTP ${response.status})`) };
  } catch (error) {
    if (error?.name !== 'AbortError') console.error('Failed to fetch container metrics:', error);
    return { available: false, reason: timeoutOr(error, await failureText(error, unreachable)) };
  }
}

// History comes from Prometheus through the Loadout Manager (never directly).
// Every failure is returned as {available: false, reason} so the charts can say
// why there is no data instead of drawing an empty or made-up one: no answer, the
// sign-in texts (utils/apiErrors.js), or the server's reason.
const API_UNREACHABLE = 'Could not reach the Loadout Manager API';
async function getHistory(path, range) {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch(`${path}?range=${encodeURIComponent(range)}`, { ...NO_FOLLOW, signal });
      if (response.ok && !isSignedOut(response)) return response.json();
      // 503: Prometheus could not answer or has no data; the message says which.
      const down = await unavailableFrom(response);
      if (down) return down;
      const failure = await readFailure(response);
      return { available: false, reason: failedText(failure, API_UNREACHABLE, `History request failed (HTTP ${response.status})`) };
    });
  } catch (error) {
    console.error('Failed to fetch history:', error);
    return { available: false, reason: timeoutOr(error, await failureText(error, API_UNREACHABLE)) };
  }
}

export const getGPUHistory = (range) => getHistory('/api/metrics/gpu/history', range);
export const getSystemHistory = (range) => getHistory('/api/metrics/system/history', range);

// With a latency filter the API reads up to 20 pages from Langfuse, one after another,
// with 10 seconds for each (api/traces.py).
export const TRACE_SCAN_TIMEOUT_MS = 210000;
const byLatency = ({ min_latency: min, max_latency: max }) => Number(min) > 0 || Boolean(max);

// `signal` (optional) aborts the request; an aborted request rejects with the
// AbortError instead of resolving, so the caller can ignore it.
export async function getTraces(params = {}, { signal } = {}) {
  try {
    const query = new URLSearchParams(params).toString();
    return await withReadLimit(async (limited) => {
      const response = await fetch(`/api/traces?${query}`, { signal: limited });
      if (response.ok) return response.json();
      // 503: no Langfuse keys, keys rejected, or Langfuse unreachable.
      const down = await unavailableFrom(response, { traces: [] });
      if (down) return down;
      if (response.status === 401) {
        return { traces: [], available: false, reason: 'Sign in required to read traces (HTTP 401): open the UI through https://ai.local/loadout/ or send an API key' };
      }
      // The status stays in front: the API's text may name another one (Langfuse's).
      const failed = `Traces request failed (HTTP ${response.status})`;
      const message = await errorDetail(response, '');
      return { traces: [], available: false, reason: message ? `${failed}: ${message}` : failed };
    }, byLatency(params) ? TRACE_SCAN_TIMEOUT_MS : undefined, { signal });
  } catch (error) {
    if (error?.name === 'AbortError') throw error;
    console.error('Failed to fetch traces:', error);
    return { traces: [], available: false, reason: timeoutOr(error, 'Traces request failed') };
  }
}

// GET /api/services/{name}/logs answers {logs: [line, ...]} (oldest first, each line
// starts with Docker's timestamp). Resolves to that, or {logs: [], error} when the
// request failed, so the viewer can say why instead of showing an empty log.
export async function getInitialLogs(serviceName, lines = 200) {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch(`/api/services/${encodeURIComponent(serviceName)}/logs?n=${lines}`, { signal });
      if (response.ok) return response.json();
      return { logs: [], error: await errorDetail(response, `Logs request failed (HTTP ${response.status})`) };
    }, DOCKER_READ_TIMEOUT_MS);
  } catch (error) {
    console.error('Failed to fetch logs:', error);
    return { logs: [], error: timeoutOr(error, 'Could not reach the Loadout Manager API') };
  }
}

export async function getAlerts() {
  try {
    const response = await fetch('/api/alerts');
    if (response.ok) {
      // GET /api/alerts returns a plain array of firing alerts.
      const data = await response.json();
      return Array.isArray(data) ? { active: data, total: data.length } : data;
    }
    return { active: [], total: 0, available: false };
  } catch (error) {
    console.error('Failed to fetch alerts:', error);
    return { active: [], total: 0, available: false };
  }
}

// {alerts: [...]}, or {alerts: [], error} when the history could not be read (an
// empty list would read as "no alerts"). `error` is no answer, the sign-in texts
// (utils/apiErrors.js), or the server's reason.
export async function getAlertHistory({ signal } = {}) {
  try {
    const response = await fetch('/api/alerts/history', { ...NO_FOLLOW, signal });
    if (response.ok && !isSignedOut(response)) return await response.json();
    const failure = await readFailure(response);
    return { alerts: [], error: failedText(failure, API_UNREACHABLE, `Alert history request failed (HTTP ${response.status})`) };
  } catch (error) {
    if (error?.name !== 'AbortError') console.error('Failed to fetch alert history:', error);
    return { alerts: [], error: await failureText(error, API_UNREACHABLE) };
  }
}

// GET /api/alerts/channels: which off-box alert channels are configured (settings
// only, never a secret) and how the last delivery went. Resolves to
// {available: true, ...body} or {available: false, reason}.
export async function getAlertChannels() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/alerts/channels', { signal });
      if (response.ok) return { available: true, ...(await response.json()) };
      return {
        available: false,
        reason: await errorDetail(response, `Alert channels request failed (HTTP ${response.status})`),
      };
    });
  } catch (error) {
    console.error('Failed to fetch alert channels:', error);
    return { available: false, reason: timeoutOr(error, 'Alert channels request failed') };
  }
}

// POST /api/alerts/channels/test: one test notification to every enabled channel.
// Resolves to {channel: {ok, at, error}}; throws the server's message otherwise
// (409 when no channel is configured, 403 without the right role).
// The server tries each channel once (10 s for a webhook, 15 s for each step of
// SMTP): a short action (utils/saveLimit.js).
export const ALERT_TEST_UNKNOWN = 'It is not known whether the test notification was sent; the server may still be sending it.';
export async function sendAlertTest() {
  return withSaveLimit(async (signal) => {
    const response = await fetch('/api/alerts/channels/test', { method: 'POST', signal });
    if (!response.ok) {
      throw await apiError(response, `Test notification failed (HTTP ${response.status})`);
    }
    return (await response.json()).results || {};
  }, SAVE_TIMEOUT_MS, ALERT_TEST_UNKNOWN);
}
