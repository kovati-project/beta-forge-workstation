// Expose API utilities

export async function getServices() {
  try {
    const response = await fetch('/api/services');
    if (response.ok) return await response.json();
    return [];
  } catch (error) {
    console.error('Failed to fetch services:', error);
    return [];
  }
}

export async function getAPIKeys() {
  try {
    const response = await fetch('/api/keys');
    if (response.ok) return await response.json();
    return [];
  } catch (error) {
    console.error('Failed to fetch API keys:', error);
    return [];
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

export async function getNetworkRoutes() {
  try {
    const response = await fetch('/api/network');
    if (response.ok) return await response.json();
    return [];
  } catch (error) {
    console.error('Failed to fetch network routes:', error);
    return [];
  }
}

export async function updateNetworkRoute(service, exposed) {
  try {
    const response = await fetch(`/api/network/routes/${service}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ exposed }),
    });
    if (response.ok) return await response.json();
    throw new Error('Failed to update route');
  } catch (error) {
    console.error('Failed to update network route:', error);
    throw error;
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
