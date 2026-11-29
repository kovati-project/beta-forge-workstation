/**
 * Setup Wizard API - First-boot configuration
 */

import { errorDetail } from './apiErrors.js';

// The wizard keeps its step and what the steps returned (including the plaintext secrets
// it generated) in sessionStorage so a reload resumes. Both must be dropped when the
// wizard is finished and when it is started over, or a re-run restores the last step
// (step 7 marks the wizard complete again) and the secrets stay in the tab.
export const WIZARD_STORAGE_KEYS = ['setup_step', 'setup_data'];
export function clearWizardState() {
  for (const key of WIZARD_STORAGE_KEYS) sessionStorage.removeItem(key);
}

// A non-2xx answer ({detail} from FastAPI) is an error, not data: the wizard
// steps read fields such as `cpu.model` straight off the result.
async function json(res, label) {
  if (!res.ok) throw new Error(await errorDetail(res, `${label} failed (HTTP ${res.status})`));
  return res.json();
}

export const setupAPI = {
  async probeHardware() {
    const res = await fetch('/api/setup/probe', { method: 'POST' });
    return json(res, 'Hardware probe');
  },

  async recommendProfile(hardware) {
    const res = await fetch('/api/setup/recommend', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(hardware),
    });
    return json(res, 'Profile recommendation');
  },

  async generateSecrets() {
    const res = await fetch('/api/setup/generate-secrets', { method: 'POST' });
    return json(res, 'Secret generation');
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
    return json(res, 'Completing setup');
  },

  async getStatus() {
    const res = await fetch('/api/setup/status');
    return json(res, 'Setup status');
  },

  async deleteCompletionFlag() {
    const res = await fetch('/api/setup/completion-flag', { method: 'DELETE' });
    return json(res, 'Resetting setup');
  },
};
