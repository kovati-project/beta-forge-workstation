/**
 * Setup Wizard API - First-boot configuration
 */

import { errorDetail } from './apiErrors.js';

export const setupAPI = {
  async probeHardware() {
    const res = await fetch('/api/setup/probe', { method: 'POST' });
    return res.json();
  },

  async recommendProfile(hardware) {
    const res = await fetch('/api/setup/recommend', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(hardware),
    });
    return res.json();
  },

  async generateSecrets() {
    const res = await fetch('/api/setup/generate-secrets', { method: 'POST' });
    return res.json();
  },

  async setupNetwork(jumpboxIp, enableCaddy) {
    const res = await fetch('/api/setup/network', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...(jumpboxIp?.trim() ? { jumpbox_ip: jumpboxIp.trim() } : {}), enable_caddy: enableCaddy }),
    });
    // A 400 (a bad jumpbox IP, say) answers {detail}: say what the server said.
    if (!res.ok) throw new Error(await errorDetail(res, `Network setup failed (HTTP ${res.status})`));
    return res.json();
  },

  async provisionStack() {
    return fetch('/api/setup/provision', { method: 'POST' });
  },

  async validateStack() {
    return fetch('/api/setup/validate', { method: 'POST' });
  },

  async markComplete() {
    const res = await fetch('/api/setup/complete', { method: 'POST' });
    return res.json();
  },

  async getStatus() {
    const res = await fetch('/api/setup/status');
    return res.json();
  },

  async deleteCompletionFlag() {
    const res = await fetch('/api/setup/completion-flag', { method: 'DELETE' });
    return res.json();
  },
};
