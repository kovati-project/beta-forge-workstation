// Expose API utilities
import { apiError, formatDetail } from './apiErrors.js';
import { NETWORK_READ_TIMEOUT_MS, withReadLimit } from './readLimit.js';
import { SAVE_TIMEOUT_MS, withSaveLimit } from './saveLimit.js';

// GET /api/keys answers {keys: [...], count}. Resolves to that, or
// { keys: [], error } when it could not be read. `signal` is the caller's deadline.
export async function getAPIKeys({ signal } = {}) {
  try {
    const response = await fetch('/api/keys', { signal });
    if (response.ok) return await response.json();
    const body = await response.json().catch(() => null);
    return { keys: [], error: formatDetail(body?.detail) || `GET /api/keys: HTTP ${response.status}` };
  } catch (error) {
    // An AbortError is the page going away, not a failure to log; a timeout is one.
    if (error?.name !== 'AbortError') console.error('Failed to fetch API keys:', error);
    return { keys: [], error: error.message || 'could not reach the API' };
  }
}

// Backend: POST /api/keys/generate?name=&scope= returns { name, key, created }
// (plus `scope` once the access layer records it). The scope is a query
// parameter; a backend that predates scope support ignores it. The list
// endpoint (GET /api/keys) reports each key's `scope` when it has one.
export async function createAPIKey(name, scope) {
  try {
    const params = new URLSearchParams({ name });
    if (scope) params.set('scope', scope);
    return await withSaveLimit(async (signal) => {
      const response = await fetch(`/api/keys/generate?${params}`, {
        method: 'POST',
        signal,
      });
      if (response.ok) return await response.json();
      const body = await response.json().catch(() => null);
      const error = new Error(formatDetail(body?.detail) || 'Failed to create key');
      error.status = response.status;
      throw error;
    });
  } catch (error) {
    console.error('Failed to create API key:', error);
    throw error;
  }
}

export async function revokeAPIKey(name) {
  try {
    return await withSaveLimit(async (signal) => {
      const response = await fetch(`/api/keys/${encodeURIComponent(name)}`, { method: 'DELETE', signal });
      if (response.ok) return await response.json();
      throw await apiError(response, `HTTP ${response.status}`);
    });
  } catch (error) {
    console.error('Failed to revoke API key:', error);
    throw error;
  }
}

// A test changes nothing: what one given up on says (utils/saveLimit.js).
export const MCP_TEST_UNKNOWN = 'The test gave no result.';

export async function testMCP(name) {
  try {
    // Backend route is POST /api/mcp/test with the server name as a query parameter.
    // The server gives the MCP server 5 s for each request: a short action.
    return await withSaveLimit(async (signal) => {
      const response = await fetch(`/api/mcp/test?name=${encodeURIComponent(name)}`, { method: 'POST', signal });
      if (response.ok) return await response.json();
      const body = await response.json().catch(() => null);
      throw new Error(formatDetail(body?.detail) || 'Connection failed');
    }, SAVE_TIMEOUT_MS, MCP_TEST_UNKNOWN);
  } catch (error) {
    console.error('MCP test failed:', error);
    throw error;
  }
}

// GET /api/network: `routes` is what Caddy serves (read from its admin API);
// routes_available is false, with routes_reason, when that could not be read.
export async function getNetworkRoutes() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/network', { signal });
      if (response.ok) return response.json();
      return { routes: [], routes_available: false, routes_reason: `GET /api/network: HTTP ${response.status}` };
    }, NETWORK_READ_TIMEOUT_MS);
  } catch (error) {
    console.error('Failed to fetch network routes:', error);
    return { routes: [], routes_available: false, routes_reason: error.message };
  }
}

// `send` is the one withService() (utils/serviceActions.js) passes in.
export async function toggleMCPService(name, enabled, send) {
  try {
    const endpoint = enabled ? 'start' : 'stop';
    const response = await send(endpoint);
    if (response.ok) return await response.json();
    throw await apiError(response, `Failed to ${endpoint} ${name}`);
  } catch (error) {
    console.error('Failed to toggle MCP service:', error);
    throw error;
  }
}
