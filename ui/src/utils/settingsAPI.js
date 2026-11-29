// Settings API utilities
import { errorDetail } from './apiErrors';

export async function getSecrets() {
  const response = await fetch('/api/secrets');
  if (!response.ok) throw new Error(`Failed to fetch secrets: ${response.status}`);
  return response.json();
}

export async function rotateSecret(key) {
  try {
    const response = await fetch(`/api/secrets/${key}/rotate`, {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to rotate secret:', error);
    throw error;
  }
}

export async function rotateAllSecrets() {
  try {
    const response = await fetch('/api/secrets/rotate-all', {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to rotate all secrets:', error);
    throw error;
  }
}

// Resolves to the network config, or {unavailable: reason} when it cannot be
// read: the caller shows the reason instead of blank or default values.
export async function getNetwork() {
  try {
    const response = await fetch('/api/network');
    if (response.ok) return await response.json();
    return { unavailable: await errorDetail(response, `HTTP ${response.status}`) };
  } catch (error) {
    console.error('Failed to fetch network config:', error);
    return { unavailable: error.message };
  }
}

export async function updateJumpboxIP(jumpboxIP) {
  try {
    const response = await fetch('/api/network', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ jumpbox_ip: jumpboxIP }),
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, 'Failed to update jumpbox IP'));
  } catch (error) {
    console.error('Failed to update jumpbox IP:', error);
    throw error;
  }
}

export async function getAuthStatus() {
  try {
    const response = await fetch('/api/auth/status');
    if (response.ok) return await response.json();
    return { running: false };
  } catch (error) {
    console.error('Failed to fetch auth status:', error);
    return { running: false };
  }
}

// {available: false, reason, users: []} when the users cannot be read.
export async function getAuthUsers() {
  try {
    const response = await fetch('/api/auth/users');
    if (response.ok) return await response.json();
    return {
      available: false,
      reason: await errorDetail(response, `HTTP ${response.status}`),
      users: [],
    };
  } catch (error) {
    console.error('Failed to fetch auth users:', error);
    return { available: false, reason: error.message, users: [] };
  }
}

export async function promoteUser(userId) {
  try {
    const response = await fetch(`/api/auth/users/${userId}/promote`, {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, 'Failed to promote user'));
  } catch (error) {
    console.error('Failed to promote user:', error);
    throw error;
  }
}

export async function demoteUser(userId) {
  try {
    const response = await fetch(`/api/auth/users/${userId}/demote`, {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, 'Failed to demote user'));
  } catch (error) {
    console.error('Failed to demote user:', error);
    throw error;
  }
}

export async function deleteUser(userId) {
  try {
    const response = await fetch(`/api/auth/users/${userId}`, {
      method: 'DELETE',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, 'Failed to delete user'));
  } catch (error) {
    console.error('Failed to delete user:', error);
    throw error;
  }
}

export async function getStackImages() {
  try {
    const response = await fetch('/api/stack/images');
    if (response.ok) return await response.json();
    return { images: [] };
  } catch (error) {
    console.error('Failed to fetch stack images:', error);
    return { images: [] };
  }
}

export async function updateAllServices() {
  try {
    const response = await fetch('/api/stack/update', {
      method: 'POST',
    });
    if (response.ok) return response; // Return response for streaming
    throw new Error(await errorDetail(response, `Update failed: HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to update services:', error);
    throw error;
  }
}

export async function rollbackService(serviceName) {
  try {
    const response = await fetch(`/api/stack/rollback/${encodeURIComponent(serviceName)}`, {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `Rollback failed: HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to rollback service:', error);
    throw error;
  }
}

// {unavailable: reason} when the config cannot be read; no invented schedule.
export async function getBackupConfig() {
  try {
    const response = await fetch('/api/backup/config');
    if (response.ok) return await response.json();
    return { unavailable: await errorDetail(response, `HTTP ${response.status}`) };
  } catch (error) {
    console.error('Failed to fetch backup config:', error);
    return { unavailable: error.message };
  }
}

export async function updateBackupSchedule(schedule) {
  try {
    const response = await fetch('/api/backup/config', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ schedule }),
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, 'Failed to update backup schedule'));
  } catch (error) {
    console.error('Failed to update backup schedule:', error);
    throw error;
  }
}

export async function getBackupHistory() {
  try {
    const response = await fetch('/api/backup/history');
    if (response.ok) return await response.json();
    return { backups: [] };
  } catch (error) {
    console.error('Failed to fetch backup history:', error);
    return { backups: [] };
  }
}

export async function runBackupNow() {
  try {
    const response = await fetch('/api/backup/run', {
      method: 'POST',
    });
    if (response.ok) return response; // Return response for streaming
    throw new Error(await errorDetail(response, `Failed to start backup (HTTP ${response.status})`));
  } catch (error) {
    console.error('Failed to start backup:', error);
    throw error;
  }
}

export async function deleteBackup(backupId) {
  try {
    const response = await fetch(`/api/backup/${encodeURIComponent(backupId)}`, {
      method: 'DELETE',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `Failed to delete backup (HTTP ${response.status})`));
  } catch (error) {
    console.error('Failed to delete backup:', error);
    throw error;
  }
}

// GET /api/setup/summary: { complete, source, completed_date, profile, secrets_generated }.
// Resolves to null when it could not be read: callers must not show "setup pending"
// for a failed request.
export async function getPlatformSetup() {
  try {
    const response = await fetch('/api/setup/summary');
    if (response.ok) return await response.json();
    return null;
  } catch (error) {
    console.error('Failed to fetch platform setup:', error);
    return null;
  }
}

export async function getConfig() {
  try {
    const response = await fetch('/api/config');
    if (response.ok) return await response.json();
    return { config: [] };
  } catch (error) {
    console.error('Failed to fetch config:', error);
    return { config: [] };
  }
}

export async function updateConfig(key, value) {
  try {
    const response = await fetch(`/api/config/${encodeURIComponent(key)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value }),
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `Failed to update config (HTTP ${response.status})`));
  } catch (error) {
    console.error('Failed to update config:', error);
    throw error;
  }
}
