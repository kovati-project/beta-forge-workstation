/**
 * Setup Wizard API - First-boot configuration
 */

import { apiError } from './apiErrors.js';
import { withReadLimit } from './readLimit.js';
import { withSaveLimit } from './saveLimit.js';

// The wizard keeps its step, the steps it finished and what the steps returned in
// sessionStorage so a reload resumes. All of it must be dropped when the wizard is
// finished and when it is started over, or a re-run restores the last step (step 7
// marks the wizard complete again).
export const WIZARD_STORAGE_KEYS = ['setup_step', 'setup_data', 'setup_completed'];
export function clearWizardState() {
  for (const key of WIZARD_STORAGE_KEYS) sessionStorage.removeItem(key);
}

// First-run gate (components/FirstRunGate.jsx): set once the gate has checked in this
// session, or once the user left the wizard; from then on the gate never redirects, so
// the wizard can always be left. Deliberately not in WIZARD_STORAGE_KEYS: finishing or
// re-running the wizard must not re-arm the gate and trap the user in it.
export const GATE_KEY = 'setup_gate_done';
export function isGateDone() {
  try { return sessionStorage.getItem(GATE_KEY) === '1'; } catch { return false; }
}
export function markGateDone() {
  try { sessionStorage.setItem(GATE_KEY, '1'); } catch { /* storage off: the gate checks again */ }
}

// Fields of the secret-generation answer. The plaintext secrets stay in Step 3's own
// state: they are never stored, and a tab that stored them before is cleaned on load.
export const SECRET_FIELDS = ['secrets', 'keys', 'kept', 'file'];
export function withoutSecrets(data) {
  const clean = { ...(data || {}) };
  for (const key of SECRET_FIELDS) delete clean[key];
  return clean;
}

// A non-2xx answer ({detail} from FastAPI) is an error, not data: the wizard
// steps read fields such as `cpu.model` straight off the result.
async function json(res, label) {
  if (!res.ok) throw await apiError(res, `${label} failed (HTTP ${res.status})`);
  return res.json();
}

// probeHardware and recommendProfile are POSTs that change nothing: reads, with a limit.
// The short steps, which only write a file (secrets, network, finish, re-run),
// have the limit of a save (utils/saveLimit.js): with no answer in time they
// reject as `unanswered`. The long ones (the stack's images, the checks, starting
// a loadout) have none here.
export const setupAPI = {
  async probeHardware() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/setup/probe', { method: 'POST', signal });
      return json(res, 'Hardware probe');
    });
  },

  async recommendProfile(hardware) {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/setup/recommend', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(hardware),
        signal,
      });
      return json(res, 'Profile recommendation');
    });
  },

  async generateSecrets() {
    return withSaveLimit(async (signal) => {
      const res = await fetch('/api/setup/generate-secrets', { method: 'POST', signal });
      return json(res, 'Secret generation');
    });
  },

  // The saved network choice: {caddy_enabled}.
  async getNetwork() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/setup/network', { signal });
      return json(res, 'Reading the network choice');
    });
  },

  // `enableCaddy` null: not sent, and the saved choice stays.
  async setupNetwork(enableCaddy) {
    return withSaveLimit(async (signal) => {
      const res = await fetch('/api/setup/network', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enable_caddy: enableCaddy ?? undefined }),
        signal,
      });
      // An error answers {detail}: say what the server said.
      if (!res.ok) throw await apiError(res, `Network setup failed (HTTP ${res.status})`);
      return res.json();
    });
  },

  // `signal` aborts the stream when the step unmounts (Back, leaving the page).
  async provisionStack(signal) {
    return fetch('/api/setup/provision', { method: 'POST', signal });
  },

  async validateStack(signal) {
    return fetch('/api/setup/validate', { method: 'POST', signal });
  },

  async markComplete() {
    return withSaveLimit(async (signal) => {
      const res = await fetch('/api/setup/complete', { method: 'POST', signal });
      return json(res, 'Completing setup');
    });
  },

  async getStatus() {
    return withReadLimit(async (signal) => {
      const res = await fetch('/api/setup/status', { signal });
      return json(res, 'Setup status');
    });
  },

  // What is really running, for the Complete screen (not an invented summary).
  // `signal`: the Complete screen's poll gives one. A read without it gets a limit.
  async getLoadoutStatus({ signal } = {}) {
    const read = async (given) => json(await fetch('/status', { signal: given }), 'Reading the stack status');
    return signal ? read(signal) : withReadLimit(read);
  },

  // Why the loadout's vLLM services would find no model; [] when it cannot be asked.
  async getModelWarnings(name) {
    try {
      return await withReadLimit(async (signal) => {
        const res = await fetch('/loadouts', { signal });
        return (res.ok && (await res.json())?.[name]?.model_warnings) || [];
      });
    } catch {
      return [];
    }
  },

  async activateProfile(name) {
    const res = await fetch(`/activate/${encodeURIComponent(name)}`, { method: 'POST' });
    if (!res.ok) throw await apiError(res, `Starting ${name} failed (HTTP ${res.status})`);
    return res.json();
  },

  async deleteCompletionFlag() {
    return withSaveLimit(async (signal) => {
      const res = await fetch('/api/setup/completion-flag', { method: 'DELETE', signal });
      return json(res, 'Resetting setup');
    });
  },
};
