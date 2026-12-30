/**
 * Admin API Client
 * Wrapper for Authentik and security management endpoints
 */

import { apiError, errorDetail, formatDetail } from './apiErrors';
import { withReadLimit } from './readLimit';
import { withSaveLimit } from './saveLimit';

// The error of a refused or failed user change. `unanswered` (as in saveLimit.js):
// the change, or part of it, may have been made and was not confirmed (no answer
// from Authentik, a 5xx, no read-back). `partlySaved`: some of it was stored.
// Either way the list no longer shows what Authentik has.
async function userChangeError(res, fallback) {
  const detail = (await res.json().catch(() => null))?.detail;
  const text = formatDetail(detail);
  const err = new Error(text || fallback);
  err.status = res.status;
  // without the API's reason, a gateway's 502/504 is no answer (apiErrors.js noAnswer)
  if (!text) err.noDetail = true;
  err.unanswered = detail?.outcome_unknown === true;
  err.partlySaved = Array.isArray(detail?.saved);
  return err;
}

export const adminAPI = {
  // GET /api/admin/status answers 200 {authentik: 'ready'} or 503 with
  // detail {authentik: 'unreachable' | 'not_ready' | 'token_not_configured',
  // message, url}. The 503 detail is returned (not thrown) so the panel can say
  // which of the three it is; anything else is an error with the API's message.
  async getStatus() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/admin/status', { signal });
      if (res.ok) return res.json();
      const body = await res.json().catch(() => null);
      const detail = body?.detail;
      if (res.status === 503 && detail && typeof detail === 'object' && detail.authentik) {
        return detail;
      }
      throw new Error(
        formatDetail(detail) || `Admin status: HTTP ${res.status}`
      );
    });
  },

  // GET /api/admin/users, /groups, /oauth2-apps and /auth-logs answer 503 when
  // there is no Authentik token or Authentik cannot be read (#289; older servers
  // answered 200 {available: false, reason}). Every failure throws with the API's
  // message, which the panel shows as "Unavailable: <message>".
  async listUsers() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/admin/users', { signal });
      if (!res.ok) throw new Error(await errorDetail(res, `Users: HTTP ${res.status}`));
      return res.json();
    });
  },

  async listGroups() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/admin/groups', { signal });
      if (!res.ok) throw new Error(await errorDetail(res, `Groups: HTTP ${res.status}`));
      return res.json();
    });
  },

  // The user changes below have a time limit (utils/saveLimit.js): with no answer
  // in time they reject as `unanswered`, and the list is read again.
  async createUser(payload) {
    return withSaveLimit(async (signal) => {
      const res = await fetch('/api/admin/users', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal,
      });
      if (!res.ok) throw await apiError(res, `Create user: ${res.status}`);
      return res.json();
    });
  },

  async updateUser(userId, payload) {
    return withSaveLimit(async (signal) => {
      const res = await fetch(`/api/admin/users/${userId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal,
      });
      if (!res.ok) throw await userChangeError(res, `Update user: ${res.status}`);
      return res.json();
    });
  },

  async deleteUser(userId) {
    return withSaveLimit(async (signal) => {
      const res = await fetch(`/api/admin/users/${userId}`, { method: 'DELETE', signal });
      if (!res.ok) throw await userChangeError(res, `Delete user: ${res.status}`);
      return res.json();
    });
  },

  // Admin role (#288): add to / remove from Authentik's superuser group. The
  // backend refuses to demote the only active admin (409 with the reason).
  async promoteUser(userId) {
    return withSaveLimit(async (signal) => {
      const res = await fetch(`/api/admin/users/${userId}/promote`, { method: 'POST', signal });
      if (!res.ok) throw await userChangeError(res, `Promote user: ${res.status}`);
      return res.json();
    });
  },

  async demoteUser(userId) {
    return withSaveLimit(async (signal) => {
      const res = await fetch(`/api/admin/users/${userId}/demote`, { method: 'POST', signal });
      if (!res.ok) throw await userChangeError(res, `Demote user: ${res.status}`);
      return res.json();
    });
  },

  async listOAuth2Apps() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/admin/oauth2-apps', { signal });
      if (!res.ok) throw new Error(await errorDetail(res, `OAuth2 apps: ${res.status}`));
      return res.json();
    });
  },

  async getSecurityPolicies() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/admin/security-policies', { signal });
      if (!res.ok) throw new Error(await errorDetail(res, `Policies: ${res.status}`));
      return res.json();
    });
  },

  async getAuthLogs(limit = 50) {
    return withReadLimit(async (signal) => {
      const res = await fetch(`/api/admin/auth-logs?limit=${limit}`, { signal });
      if (!res.ok) throw new Error(await errorDetail(res, `Logs: ${res.status}`));
      return res.json();
    });
  },

  // API Key management
  async listKeys(limitMs) {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/keys', { signal });
      if (!res.ok) throw new Error(await errorDetail(res, `API keys: HTTP ${res.status}`));
      return res.json();
    }, limitMs);
  },

  // Always send a scope: the backend makes a key with no scope an admin key.
  async generateKey(name, scope) {
    if (!scope) throw new Error('Choose what the key may do');
    const params = new URLSearchParams({ name, scope });
    return withSaveLimit(async (signal) => {
      const res = await fetch(`/api/keys/generate?${params}`, { method: 'POST', signal });
      if (!res.ok) {
        const error = new Error(await errorDetail(res, `Generate key: ${res.status}`));
        error.status = res.status;
        throw error;
      }
      return res.json();
    });
  },

  async deleteKey(name) {
    return withSaveLimit(async (signal) => {
      const res = await fetch(`/api/keys/${encodeURIComponent(name)}`, { method: 'DELETE', signal });
      if (!res.ok) {
        throw new Error(await errorDetail(res, `Delete key: ${res.status}`));
      }
      return res.json();
    });
  },
};
