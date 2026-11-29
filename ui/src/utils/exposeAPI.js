// Expose API utilities

// GET /api/services answers {name: {status, port, ...}}. Resolves to
// { services, error }: `error` says why `services` is empty when it could not be read.
export async function getServices() {
  try {
    const response = await fetch('/api/services');
    if (response.ok) return { services: await response.json(), error: null };
    return { services: {}, error: `GET /api/services: HTTP ${response.status}` };
  } catch (error) {
    console.error('Failed to fetch services:', error);
    return { services: {}, error: error.message || 'could not reach the API' };
  }
}

// GET /api/keys answers {keys: [...], count}. Resolves to that, or
// { keys: [], error } when it could not be read.
export async function getAPIKeys() {
  try {
    const response = await fetch('/api/keys');
    if (response.ok) return await response.json();
    const body = await response.json().catch(() => null);
    return { keys: [], error: body?.detail || `GET /api/keys: HTTP ${response.status}` };
  } catch (error) {
    console.error('Failed to fetch API keys:', error);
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
    const response = await fetch(`/api/keys/generate?${params}`, {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || 'Failed to create key');
  } catch (error) {
    console.error('Failed to create API key:', error);
    throw error;
  }
}

export async function revokeAPIKey(name) {
  try {
    const response = await fetch(`/api/keys/${encodeURIComponent(name)}`, { method: 'DELETE' });
    if (response.ok) return await response.json();
    throw new Error('Failed to revoke key');
  } catch (error) {
    console.error('Failed to revoke API key:', error);
    throw error;
  }
}

export async function testMCP(name) {
  try {
    // Backend route is POST /api/mcp/test with the server name as a query parameter.
    const response = await fetch(`/api/mcp/test?name=${encodeURIComponent(name)}`, { method: 'POST' });
    if (response.ok) return await response.json();
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || 'Connection failed');
  } catch (error) {
    console.error('MCP test failed:', error);
    throw error;
  }
}

// GET /api/network: `routes` is what Caddy serves (read from its admin API);
// routes_available is false, with routes_reason, when that could not be read.
export async function getNetworkRoutes() {
  try {
    const response = await fetch('/api/network');
    if (response.ok) return await response.json();
    return { routes: [], routes_available: false, routes_reason: `GET /api/network: HTTP ${response.status}` };
  } catch (error) {
    console.error('Failed to fetch network routes:', error);
    return { routes: [], routes_available: false, routes_reason: error.message };
  }
}

export async function toggleMCPService(name, enabled) {
  try {
    const endpoint = enabled ? 'start' : 'stop';
    const response = await fetch(`/api/services/${name}/${endpoint}`, {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || `Failed to ${endpoint} ${name}`);
  } catch (error) {
    console.error('Failed to toggle MCP service:', error);
    throw error;
  }
}
