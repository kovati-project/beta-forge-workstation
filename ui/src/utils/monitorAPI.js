// Monitor API utilities
import { errorDetail } from './apiErrors.js';

export async function getGPUMetrics() {
  try {
    const response = await fetch('/api/metrics/gpu');
    if (response.ok) return await response.json();
    return {};
  } catch (error) {
    console.error('Failed to fetch GPU metrics:', error);
    return {};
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

export async function getContainerMetrics() {
  try {
    const response = await fetch('/api/metrics/containers');
    if (response.ok) return await response.json();
    return [];
  } catch (error) {
    console.error('Failed to fetch container metrics:', error);
    return [];
  }
}

export async function getTraces(params = {}) {
  try {
    const query = new URLSearchParams(params).toString();
    const response = await fetch(`/api/traces?${query}`);
    if (response.ok) return await response.json();
    if (response.status === 401) {
      return { traces: [], available: false, reason: 'Sign in required to read traces (HTTP 401): open the UI through https://ai.local/loadout/ or send an API key' };
    }
    return { traces: [], available: false, reason: `Traces request failed (HTTP ${response.status})` };
  } catch (error) {
    console.error('Failed to fetch traces:', error);
    return { traces: [], available: false, reason: 'Traces request failed' };
  }
}

export async function getInitialLogs(serviceName, lines = 200) {
  try {
    const response = await fetch(
      `/api/services/${serviceName}/logs?n=${lines}`
    );
    if (response.ok) return await response.json();
    return { lines: [] };
  } catch (error) {
    console.error('Failed to fetch logs:', error);
    return { lines: [] };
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
    return { active: [], total: 0 };
  } catch (error) {
    console.error('Failed to fetch alerts:', error);
    return { active: [], total: 0 };
  }
}

export async function getAlertHistory() {
  try {
    const response = await fetch('/api/alerts/history');
    if (response.ok) return await response.json();
    return { alerts: [] };
  } catch (error) {
    console.error('Failed to fetch alert history:', error);
    return { alerts: [] };
  }
}

// GET /api/alerts/channels: which off-box alert channels are configured (settings
// only, never a secret) and how the last delivery went. Resolves to
// {available: true, ...body} or {available: false, reason}.
export async function getAlertChannels() {
  try {
    const response = await fetch('/api/alerts/channels');
    if (response.ok) return { available: true, ...(await response.json()) };
    return {
      available: false,
      reason: await errorDetail(response, `Alert channels request failed (HTTP ${response.status})`),
    };
  } catch (error) {
    console.error('Failed to fetch alert channels:', error);
    return { available: false, reason: 'Alert channels request failed' };
  }
}

// POST /api/alerts/channels/test: one test notification to every enabled channel.
// Resolves to {channel: {ok, at, error}}; throws the server's message otherwise
// (409 when no channel is configured, 403 without the right role).
export async function sendAlertTest() {
  const response = await fetch('/api/alerts/channels/test', { method: 'POST' });
  if (!response.ok) {
    throw new Error(await errorDetail(response, `Test notification failed (HTTP ${response.status})`));
  }
  return (await response.json()).results || {};
}
